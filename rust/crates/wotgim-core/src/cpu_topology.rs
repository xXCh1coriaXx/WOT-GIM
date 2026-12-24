//! CPU layout for `/api/status`, matching `detect_cpu_topology` in `textures/scripts/hw_compute.py`.

pub struct CpuTopology {
    pub logical_cpus: usize,
    /// Logical processor indices of the efficient cores; empty unless the CPU is hybrid.
    pub e_cores: Vec<usize>,
}

impl CpuTopology {
    pub fn hybrid(&self) -> bool {
        !self.e_cores.is_empty()
    }

    pub fn recommended_workers(&self) -> usize {
        if self.hybrid() {
            self.e_cores.len().saturating_sub(2).clamp(2, 10)
        } else {
            self.logical_cpus.clamp(2, 10)
        }
    }
}

pub fn detect() -> CpuTopology {
    #[cfg(windows)]
    if let Some(topology) = read_processor_cores().and_then(|raw| parse(&raw)) {
        return topology;
    }
    CpuTopology {
        logical_cpus: std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4),
        e_cores: Vec::new(),
    }
}

#[cfg(windows)]
fn read_processor_cores() -> Option<Vec<u8>> {
    use windows_sys::Win32::System::SystemInformation::{
        GetLogicalProcessorInformationEx, RelationProcessorCore,
    };
    let mut len = 0u32;
    // SAFETY: a null buffer with length 0 only asks for the needed size.
    unsafe { GetLogicalProcessorInformationEx(RelationProcessorCore, std::ptr::null_mut(), &mut len) };
    let mut buf = vec![0u8; len as usize];
    // SAFETY: the buffer holds `len` bytes; the records are read back as unaligned bytes.
    let ok = unsafe {
        GetLogicalProcessorInformationEx(RelationProcessorCore, buf.as_mut_ptr().cast(), &mut len)
    };
    (ok != 0).then(|| {
        buf.truncate(len as usize);
        buf
    })
}

/// Parses `SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX` core records (processor group 0 only).
#[cfg(any(windows, test))]
fn parse(raw: &[u8]) -> Option<CpuTopology> {
    const WORD: usize = std::mem::size_of::<usize>();
    let u16_at = |b: &[u8], at: usize| Some(u16::from_le_bytes(b.get(at..at + 2)?.try_into().ok()?));
    let mut cores: Vec<(u8, usize)> = Vec::new(); // (efficiency class, logical processor)
    let mut rest = raw;
    while rest.len() >= 8 {
        let relationship = u32::from_le_bytes(rest[..4].try_into().ok()?);
        let size = u32::from_le_bytes(rest[4..8].try_into().ok()?) as usize;
        if size == 0 || size > rest.len() {
            break;
        }
        let (record, next) = rest.split_at(size);
        rest = next;
        if relationship != 0 || size < 32 {
            continue;
        }
        let efficiency = record[9];
        // Header 8, then flags, class, 20 reserved bytes, group count and the group masks.
        for group in 0..u16_at(record, 30)? as usize {
            let at = 32 + group * (WORD + 8);
            let Some(entry) = record.get(at..at + WORD + 8) else { break };
            if u16_at(entry, WORD)? == 0 {
                let mask = usize::from_le_bytes(entry[..WORD].try_into().ok()?);
                cores.extend((0..usize::BITS as usize).filter(|bit| mask >> bit & 1 != 0).map(|lp| (efficiency, lp)));
            }
        }
    }
    let top = cores.iter().map(|c| c.0).max()?;
    // As in Python: class 0 is efficient only when a higher class exists.
    let e_cores = cores.iter().filter(|c| c.0 == 0 && top > 0).map(|c| c.1).collect();
    Some(CpuTopology { logical_cpus: cores.len(), e_cores })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn core(efficiency: u8, mask: usize) -> Vec<u8> {
        let size = 32 + std::mem::size_of::<usize>() + 8;
        let mut r = vec![0u8; size];
        r[4..8].copy_from_slice(&(size as u32).to_le_bytes());
        r[9] = efficiency;
        r[30] = 1;
        r[32..32 + std::mem::size_of::<usize>()].copy_from_slice(&mask.to_le_bytes());
        r
    }

    #[test]
    fn six_identical_cores_are_not_hybrid() {
        let raw: Vec<u8> = (0..6).flat_map(|i| core(0, 0b11 << (2 * i))).collect();
        let cpu = parse(&raw).unwrap();
        assert!(!cpu.hybrid());
        assert_eq!((cpu.logical_cpus, cpu.recommended_workers()), (12, 10));
    }

    #[test]
    fn efficient_cores_set_the_worker_count() {
        let raw: Vec<u8> = (0..8).flat_map(|i| core(u8::from(i < 2), 1 << i)).collect();
        let cpu = parse(&raw).unwrap();
        assert_eq!(cpu.e_cores, [2, 3, 4, 5, 6, 7]);
        assert_eq!(cpu.recommended_workers(), 4);
    }
}
