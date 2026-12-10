//! Turns addresses from a trace into module, owner and function name.
use crate::{etw::read::{Image, Trace}, pe::{Pe, PdbId, undecorate}};
use pdb2::FallibleIterator;
use std::{collections::HashMap, env, fs, io, os::windows::process::CommandExt, path::{Path, PathBuf}, process::Command, rc::Rc, time::SystemTime};
use windows_sys::Win32::{Storage::FileSystem::QueryDosDeviceW, System::Threading::CREATE_NO_WINDOW};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Owner {
    /// Our D3D11 proxy.
    Proxy,
    Game,
    /// The Python interpreter inside the game.
    Script,
    /// The game's thread library (TBB).
    TaskLibrary,
    /// RivaTuner, which caps the frame rate inside the game.
    Limiter,
    GraphicsDriver,
    Kernel,
    Windows,
    Other,
}

#[derive(Debug, Clone)]
pub struct Frame {
    pub module: Rc<str>,
    pub owner: Owner,
    /// Start of the function, or the plain address if its start is unknown.
    pub start: u32,
    pub name: Option<Rc<str>>,
}

impl Frame {
    pub fn label(&self) -> String {
        match &self.name {
            Some(name) => format!("{}!{name}", self.module),
            None => format!("{}!fn_{:x}", self.module, self.start),
        }
    }
    pub fn is(&self, names: &[&str]) -> bool {
        self.name.as_ref().is_some_and(|n| names.contains(&&**n))
    }
}

struct Module {
    image: Image,
    name: Rc<str>,
    owner: Owner,
    pe: Option<Pe>,
    names: HashMap<u32, Rc<str>>,
}

pub struct Symbols {
    images: Vec<Image>,
    modules: HashMap<u64, Module>,
    frames: HashMap<u64, Frame>,
    drives: Vec<(String, String)>,
    cache: PathBuf,
    recorded: SystemTime,
    /// What could not be read or matched, for the report.
    pub notes: Vec<String>,
}

impl Symbols {
    pub fn new(trace: &Trace, cache: PathBuf) -> Self {
        let mut images = trace.images.clone();
        images.sort_by_key(|i| i.base);
        Symbols {
            images, modules: HashMap::new(), frames: HashMap::new(), drives: drives(), cache, recorded: trace.recorded, notes: Vec::new(),
        }
    }

    pub fn frame(&mut self, address: u64) -> Frame {
        if let Some(frame) = self.frames.get(&address) {
            return frame.clone();
        }
        let frame = self.find(address);
        self.frames.insert(address, frame.clone());
        frame
    }

    fn find(&mut self, address: u64) -> Frame {
        let i = self.images.partition_point(|i| i.base <= address);
        let image = i.checked_sub(1).map(|i| &self.images[i]).filter(|i| address < i.base + i.size).cloned();
        let Some(image) = image else {
            let owner = if address >> 63 == 1 { Owner::Kernel } else { Owner::Other };
            return Frame { module: "unknown".into(), owner, start: address as u32, name: None };
        };
        if !self.modules.contains_key(&image.base) {
            let module = self.load(image.clone());
            self.modules.insert(image.base, module);
        }
        let module = &self.modules[&image.base];
        let rva = (address - image.base) as u32;
        let start = module.pe.as_ref().and_then(|pe| pe.function(rva)).unwrap_or(rva);
        Frame {
            module: module.name.clone(),
            owner: module.owner,
            start,
            name: module.names.get(&start).cloned(),
        }
    }

    fn load(&mut self, image: Image) -> Module {
        let path = self.local_path(&image.path);
        let name = image.module();
        let owner = owner(&path, &name, image.base);
        let mut module = Module {
            name: if owner == Owner::Proxy { "proxy".into() } else { name.as_str().into() },
            image, owner, pe: None, names: HashMap::new(),
        };
        let pe = match Pe::open(&path) {
            Ok(pe) => pe,
            Err(error) => {
                self.notes.push(format!("{name}: can't read {} ({error})", path.display()));
                return module;
            }
        };
        // Windows only records the link time of drivers, so also check when the file was last written.
        let relinked = module.image.timestamp != 0 && pe.timestamp != module.image.timestamp;
        let rewritten = fs::metadata(&path).and_then(|m| m.modified()).is_ok_and(|time| time > self.recorded);
        if relinked || rewritten || pe.image_size as u64 != module.image.size {
            self.notes.push(format!("{name}: the file changed since the trace, so its functions have no names"));
            return module;
        }
        let mut names = pe.exports();
        for name in names.values_mut() {
            *name = undecorate(name, false);
        }
        names.extend(pe.coff_names());
        if owner == Owner::Game {
            for (function, name) in pe.virtual_names() {
                names.entry(function).or_insert(name);
            }
        }
        if let Some(id) = pe.pdb_id() && matches!(owner, Owner::Proxy | Owner::Windows | Owner::Kernel) {
            match self.pdb(&id, owner).and_then(|file| read_pdb(&file, &id)) {
                Ok(found) => names.extend(found),
                Err(error) => self.notes.push(format!("{name}: no PDB ({error}), using exported names")),
            }
        }
        module.names = names.into_iter().map(|(rva, name)| (rva, name.into())).collect();
        module.pe = Some(pe);
        module
    }

    /// Traces use device paths such as \Device\HarddiskVolume3\Windows.
    fn local_path(&self, path: &str) -> PathBuf {
        let root = env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
        if let Some(rest) = path.strip_prefix(r"\SystemRoot\") {
            return Path::new(&root).join(rest);
        }
        let device = |(device, drive): &(String, String)| Some(format!("{drive}{}", path.strip_prefix(device.as_str())?));
        self.drives.iter().find_map(device).unwrap_or_else(|| path.trim_start_matches(r"\??\").into()).into()
    }

    fn pdb(&self, id: &PdbId, owner: Owner) -> io::Result<PathBuf> {
        if owner == Owner::Proxy {
            return crate::home::proxy_pdb().ok_or_else(|| io::Error::other("G.I.M.'s d3d11.pdb was not found"));
        }
        let name = id.path.rsplit('\\').next().unwrap_or(&id.path);
        if name.is_empty() || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b)) {
            return Err(io::Error::other("unusual PDB name"));
        }
        let g = &id.guid;
        let guid: String = [3, 2, 1, 0, 5, 4, 7, 6, 8, 9, 10, 11, 12, 13, 14, 15].iter().map(|&i| format!("{:02X}", g[i])).collect();
        let folder = self.cache.join(name).join(format!("{guid}{:X}", id.age));
        let (file, missing) = (folder.join(name), folder.join("missing"));
        if file.is_file() {
            return Ok(file);
        }
        if missing.is_file() {
            return Err(io::Error::other("Microsoft has none"));
        }
        fs::create_dir_all(&folder)?;
        let part = folder.join("download");
        let url = format!("https://msdl.microsoft.com/download/symbols/{name}/{guid}{:X}/{name}", id.age);
        let curl = Command::new("curl.exe").creation_flags(CREATE_NO_WINDOW).args(["-sSLf", "--max-time", "120", "-w", "%{http_code}", "-o"]).arg(&part).arg(url).output()?;
        if curl.status.success() {
            fs::rename(part, &file)?;
            return Ok(file);
        }
        if curl.stdout == b"404" {
            fs::write(missing, "")?;
        }
        Err(io::Error::other(String::from_utf8_lossy(&curl.stderr).trim().to_owned()))
    }
}

fn drives() -> Vec<(String, String)> {
    (b'A'..=b'Z').filter_map(|letter| {
        let drive = format!("{}:", letter as char);
        let name: Vec<u16> = drive.encode_utf16().chain([0]).collect();
        let mut target = [0u16; 512];
        let length = unsafe { QueryDosDeviceW(name.as_ptr(), target.as_mut_ptr(), target.len() as u32) };
        let end = target.iter().position(|&c| c == 0)?;
        (length != 0).then(|| (String::from_utf16_lossy(&target[..end]), drive))
    }).collect()
}

fn owner(path: &Path, module: &str, base: u64) -> Owner {
    let path = path.to_string_lossy().to_lowercase();
    match module {
        _ if base >> 63 == 1 => Owner::Kernel,
        "rtsshooks64.dll" => Owner::Limiter,
        _ if module.starts_with("tbb") => Owner::TaskLibrary,
        _ if path.contains(r"\driverstore\") => Owner::GraphicsDriver,
        _ if path.contains(r":\windows\") => Owner::Windows,
        "d3d11.dll" => Owner::Proxy,
        "python27.dll" => Owner::Script,
        // The C++ runtime the game ships is Microsoft's.
        _ if ["msvcp", "vcruntime", "ucrtbase", "concrt"].iter().any(|p| module.starts_with(p)) => Owner::Windows,
        _ if module.ends_with(".exe") => Owner::Game,
        _ => Owner::Other,
    }
}

fn read_pdb(file: &Path, id: &PdbId) -> io::Result<HashMap<u32, String>> {
    let read = || -> pdb2::Result<Option<HashMap<u32, String>>> {
        let mut pdb = pdb2::PDB::open(fs::File::open(file)?)?;
        if pdb.pdb_information()?.guid.to_bytes_le() != id.guid {
            return Ok(None);
        }
        let addresses = pdb.address_map()?;
        let mut names = HashMap::new();
        let globals = pdb.global_symbols()?;
        let mut symbols = globals.iter();
        while let Some(symbol) = symbols.next()? {
            if let Ok(pdb2::SymbolData::Public(public)) = symbol.parse() && public.function
                && let Some(rva) = public.offset.to_rva(&addresses) {
                names.insert(rva.0, undecorate(&public.name.to_string(), false));
            }
        }
        let info = pdb.debug_information()?;
        let mut modules = info.modules()?;
        while let Some(module) = modules.next()? {
            let Some(module) = pdb.module_info(&module)? else { continue };
            let mut symbols = module.symbols()?;
            while let Some(symbol) = symbols.next()? {
                if let Ok(pdb2::SymbolData::Procedure(procedure)) = symbol.parse()
                    && let Some(rva) = procedure.offset.to_rva(&addresses) {
                    names.insert(rva.0, procedure.name.to_string().into_owned());
                }
            }
        }
        Ok(Some(names))
    };
    read().map_err(io::Error::other)?.ok_or_else(|| io::Error::other("the PDB is from another build"))
}
