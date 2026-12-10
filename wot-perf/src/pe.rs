//! Reads what a Windows EXE or DLL on disk tells us about its functions.
use std::{collections::HashMap, fs, io, path::Path};

pub struct Pe {
    data: Vec<u8>,
    sections: Vec<Section>,
    optional: usize,
    base: u64,
    pub timestamp: u32,
    pub image_size: u32,
    /// Start and end of every function that has unwind data, sorted. Split functions map to one start.
    functions: Vec<(u32, u32, u32)>,
}

struct Section {
    rva: u32,
    size: u32,
    file: u32,
    code: bool,
}

/// Identifies the PDB that belongs to a file.
pub struct PdbId {
    pub path: String,
    pub guid: [u8; 16],
    pub age: u32,
}

impl Pe {
    pub fn open(path: &Path) -> io::Result<Self> {
        let mut pe = Pe {
            data: fs::read(path)?, sections: Vec::new(), optional: 0, base: 0,
            timestamp: 0, image_size: 0, functions: Vec::new(),
        };
        let header = pe.raw32(0x3c) as usize;
        pe.optional = header + 24;
        if pe.data.get(header..header + 4) != Some(b"PE\0\0") || pe.raw32(pe.optional) & 0xffff != 0x20b {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "Not a 64-bit Windows program"));
        }
        pe.timestamp = pe.raw32(header + 8);
        pe.image_size = pe.raw32(pe.optional + 56);
        pe.base = pe.raw64(pe.optional + 24);
        let table = pe.optional + (pe.raw32(header + 20) & 0xffff) as usize;
        pe.sections = (0..(pe.raw32(header + 6) & 0xffff) as usize).map(|i| table + 40 * i).map(|s| Section {
            rva: pe.raw32(s + 12),
            size: pe.raw32(s + 8).min(pe.raw32(s + 16)),
            file: pe.raw32(s + 20),
            code: pe.raw32(s + 36) & 0x2000_0000 != 0,
        }).collect();

        let (start, size) = pe.directory(3);
        let mut functions: Vec<_> = (0..size / 12).map(|i| start + 12 * i)
            .map(|f| (pe.u32(f), pe.u32(f + 4), pe.primary(f))).filter(|f| f.0 != 0).collect();
        functions.sort_unstable();
        pe.functions = functions;
        Ok(pe)
    }

    fn raw32(&self, at: usize) -> u32 {
        self.data.get(at..at + 4).map_or(0, |b| u32::from_le_bytes(b.try_into().unwrap()))
    }
    fn raw64(&self, at: usize) -> u64 {
        self.raw32(at) as u64 | (self.raw32(at + 4) as u64) << 32
    }
    fn offset(&self, rva: u32) -> Option<usize> {
        let s = self.sections.iter().find(|s| rva >= s.rva && rva < s.rva + s.size)?;
        Some((rva - s.rva + s.file) as usize)
    }
    fn u32(&self, rva: u32) -> u32 {
        self.offset(rva).map_or(0, |at| self.raw32(at))
    }
    fn text(&self, rva: u32) -> String {
        let bytes = self.offset(rva).map_or(&[][..], |at| &self.data[at..]);
        let end = bytes.iter().position(|&b| b == 0).unwrap_or(0);
        String::from_utf8_lossy(&bytes[..end]).into_owned()
    }
    fn directory(&self, index: usize) -> (u32, u32) {
        (self.raw32(self.optional + 112 + 8 * index), self.raw32(self.optional + 116 + 8 * index))
    }
    fn is_code(&self, rva: u64) -> bool {
        self.sections.iter().any(|s| s.code && rva >= s.rva as u64 && rva < (s.rva + s.size) as u64)
    }

    /// The compiler can split a function. Its parts point back to the first one.
    fn primary(&self, mut entry: u32) -> u32 {
        for _ in 0..32 {
            let unwind = self.u32(entry + 8);
            let info = self.u32(unwind);
            if (info >> 3) & 4 == 0 {
                break;
            }
            let codes = (info >> 16) & 0xff;
            entry = unwind + 4 + 2 * ((codes + 1) & !1);
        }
        self.u32(entry)
    }

    /// Start of the function that contains this address.
    pub fn function(&self, rva: u32) -> Option<u32> {
        let i = self.functions.partition_point(|f| f.0 <= rva);
        self.functions.get(i.checked_sub(1)?).filter(|f| rva < f.1).map(|f| f.2)
    }

    pub fn pdb_id(&self) -> Option<PdbId> {
        let (start, size) = self.directory(6);
        (0..size / 28).map(|i| start + 28 * i).find_map(|d| {
            let at = self.raw32(self.offset(d)? + 24) as usize;
            if self.u32(d + 12) != 2 || self.data.get(at..at + 4)? != b"RSDS" {
                return None;
            }
            let name = self.data.get(at + 24..)?.split(|&b| b == 0).next()?;
            Some(PdbId {
                path: String::from_utf8_lossy(name).into_owned(),
                guid: self.data[at + 4..at + 20].try_into().ok()?,
                age: self.raw32(at + 20),
            })
        })
    }

    pub fn exports(&self) -> HashMap<u32, String> {
        let (table, size) = self.directory(0);
        let (names, ordinals, addresses) = (self.u32(table + 32), self.u32(table + 36), self.u32(table + 28));
        (0..if size == 0 { 0 } else { self.u32(table + 24) }).filter_map(|i| {
            let ordinal = self.u32(ordinals + 2 * i) & 0xffff;
            let address = self.u32(addresses + 4 * ordinal);
            let forwarded = address >= table && address < table + size;
            (!forwarded).then(|| (address, self.text(self.u32(names + 4 * i))))
        }).collect()
    }

    /// Function names left in the file by GNU-style linkers.
    pub fn coff_names(&self) -> HashMap<u32, String> {
        let header = self.optional - 24;
        let (table, count) = (self.raw32(header + 12) as usize, self.raw32(header + 16) as usize);
        let strings = table + 18 * count;
        let mut names = HashMap::new();
        let mut i = 0;
        while table != 0 && i < count {
            let at = table + 18 * i;
            let Some(symbol) = self.data.get(at..at + 18) else { break };
            let section = i16::from_le_bytes([symbol[12], symbol[13]]);
            let is_function = symbol[14] == 0x20;
            if is_function && section > 0 && let Some(s) = self.sections.get(section as usize - 1) {
                let start = if self.raw32(at) == 0 { strings + self.raw32(at + 4) as usize } else { at };
                let limit = if self.raw32(at) == 0 { 4096 } else { 8 };
                let bytes = &self.data[start..(start + limit).min(self.data.len())];
                let name = bytes.split(|&b| b == 0).next().unwrap_or(&[]);
                names.insert(s.rva + self.raw32(at + 8), String::from_utf8_lossy(name).into_owned());
            }
            i += 1 + symbol[17] as usize;
        }
        names
    }

    /// Names virtual functions after their class, using the type information C++ keeps in the file.
    ///
    /// Derived classes list inherited functions too, so a function belongs to the one class that
    /// all the others derive from. If there is no such class (the linker merges identical
    /// functions), it gets no name rather than a wrong one.
    pub fn virtual_names(&self) -> HashMap<u32, String> {
        let mut classes: HashMap<u32, (String, Vec<u32>)> = HashMap::new(); // type -> name, itself and bases
        let mut owners: HashMap<u32, Vec<(u32, u32, u32)>> = HashMap::new(); // function -> type, offset, slot
        for section in self.sections.iter().filter(|s| !s.code) {
            let mut rva = section.rva;
            while rva + 16 <= section.rva + section.size {
                let table = rva;
                rva += 8;
                let Some((offset, kind, bases)) = self.locator(table) else { continue };
                classes.entry(kind).or_insert_with(|| (self.text(kind + 16), bases));
                for slot in 0.. {
                    let target = self.pointer(rva);
                    if !self.is_code(target) {
                        break;
                    }
                    owners.entry(target as u32).or_default().push((kind, offset, slot));
                    rva += 8;
                }
            }
        }
        owners.into_iter().filter_map(|(function, owners)| {
            let first = owners.iter().min_by_key(|o| (classes[&o.0].1.len(), o.1))?;
            if !owners.iter().all(|o| classes[&o.0].1.contains(&first.0)) {
                return None;
            }
            let class = undecorate(classes[&first.0].0.trim_start_matches('.'), true);
            let part = if first.1 == 0 { String::new() } else { format!("[+0x{:x}]", first.1) };
            Some((function, format!("{class}{part}::vfunc_{}", first.2)))
        }).collect()
    }

    fn pointer(&self, rva: u32) -> u64 {
        self.offset(rva).map_or(0, |at| self.raw64(at)).wrapping_sub(self.base)
    }

    /// Reads the type record in front of a virtual function table: offset, type, base types.
    fn locator(&self, rva: u32) -> Option<(u32, u32, Vec<u32>)> {
        let at = u32::try_from(self.pointer(rva)).ok().filter(|&p| p != 0)?;
        if self.u32(at) != 1 || self.u32(at + 20) != at {
            return None;
        }
        let hierarchy = self.u32(at + 16);
        let (count, list) = (self.u32(hierarchy + 8).min(256), self.u32(hierarchy + 12));
        let bases = (0..count).map(|i| self.u32(self.u32(list + 4 * i))).collect();
        Some((self.u32(at + 4), self.u32(at + 12), bases))
    }
}

/// Turns a Microsoft C++ name into a readable one.
pub fn undecorate(name: &str, is_type: bool) -> String {
    use windows_sys::Win32::System::Diagnostics::Debug::*;
    if !name.starts_with('?') {
        return name.into();
    }
    let input: Vec<u8> = name.bytes().chain([0]).collect();
    let mut output = [0u8; 2048];
    let flags = if is_type { 0x2800 } else { UNDNAME_NAME_ONLY };
    let length = unsafe { UnDecorateSymbolName(input.as_ptr(), output.as_mut_ptr(), output.len() as u32, flags) };
    if length == 0 {
        return name.into();
    }
    let text = String::from_utf8_lossy(&output[..length as usize]).into_owned();
    ["class ", "struct ", "enum ", "union "].iter().fold(text, |t, word| t.replace(word, ""))
}
