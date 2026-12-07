#!/usr/bin/env python3
"""
hw_compute.py - Hardware compute topology, E-core affinity pinning, and device discovery.

Detects Intel hybrid P-core / E-core topology on Windows via GetLogicalProcessorInformationEx,
pins worker threads and subprocesses to E-cores at below-normal priority so P-cores stay
responsive, and safely probes OpenVINO NPU / iGPU availability.
"""

from __future__ import annotations

import ctypes
import functools
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence, Union

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
THREAD_PRIORITY_BELOW_NORMAL = -1
RELATION_PROCESSOR_CORE = 0
ERROR_INSUFFICIENT_BUFFER = 122


def _fallback_topology() -> Dict[str, Any]:
    total = os.cpu_count() or 4
    cores = list(range(total))
    mask = (1 << total) - 1
    return {
        "hybrid": False,
        "e_cores": [],
        "p_cores": cores,
        "e_core_mask": mask,
        "total_cores": total,
        "recommended_workers": max(2, min(10, total)),
    }


@functools.lru_cache(maxsize=1)
def detect_cpu_topology() -> Dict[str, Any]:
    """Detects hybrid CPU P-core / E-core topology on Windows via GetLogicalProcessorInformationEx."""
    if sys.platform != "win32":
        return _fallback_topology()

    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_lpi = kernel32.GetLogicalProcessorInformationEx
        get_lpi.argtypes = [wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        get_lpi.restype = wintypes.BOOL

        buf_len = wintypes.DWORD(0)
        ok = get_lpi(RELATION_PROCESSOR_CORE, None, ctypes.byref(buf_len))
        if not ok and ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER:
            return _fallback_topology()

        buf = (ctypes.c_ubyte * buf_len.value)()
        if not get_lpi(RELATION_PROCESSOR_CORE, buf, ctypes.byref(buf_len)):
            return _fallback_topology()

        raw = bytes(buf[: buf_len.value])
        core_entries: List[tuple[int, List[int]]] = []
        offset = 0
        ptr_size = ctypes.sizeof(ctypes.c_size_t)
        group_affinity_size = ptr_size + 8  # KAFFINITY + WORD Group + WORD Reserved[3]

        while offset + 8 <= len(raw):
            relationship = int.from_bytes(raw[offset : offset + 4], "little")
            size = int.from_bytes(raw[offset + 4 : offset + 8], "little")
            if size <= 0 or offset + size > len(raw):
                break

            if relationship == RELATION_PROCESSOR_CORE and size >= 32:
                proc_off = offset + 8
                eff_class = raw[proc_off + 1]
                group_count = int.from_bytes(raw[proc_off + 22 : proc_off + 24], "little")
                lp_indices: List[int] = []
                for g_idx in range(group_count):
                    ga_off = proc_off + 24 + g_idx * group_affinity_size
                    if ga_off + group_affinity_size > offset + size:
                        break
                    mask = int.from_bytes(raw[ga_off : ga_off + ptr_size], "little")
                    group = int.from_bytes(raw[ga_off + ptr_size : ga_off + ptr_size + 2], "little")
                    if group == 0:
                        bit = 0
                        m = mask
                        while m:
                            if m & 1:
                                lp_indices.append(bit)
                            m >>= 1
                            bit += 1
                if lp_indices:
                    core_entries.append((eff_class, lp_indices))

            offset += size

        if not core_entries:
            return _fallback_topology()

        classes = {eff for eff, _ in core_entries}
        total_cores = sum(len(lps) for _, lps in core_entries)
        if len(classes) <= 1:
            all_cores = sorted(lp for _, lps in core_entries for lp in lps)
            return {
                "hybrid": False,
                "e_cores": [],
                "p_cores": all_cores,
                "e_core_mask": (1 << total_cores) - 1,
                "total_cores": total_cores,
                "recommended_workers": max(2, min(10, total_cores)),
            }

        e_cores = sorted(lp for eff, lps in core_entries if eff == 0 for lp in lps)
        p_cores = sorted(lp for eff, lps in core_entries if eff > 0 for lp in lps)
        e_core_mask = 0
        for lp in e_cores:
            e_core_mask |= 1 << lp

        if not e_cores:
            return _fallback_topology()

        recommended_workers = min(10, max(2, len(e_cores) - 2))
        return {
            "hybrid": True,
            "e_cores": e_cores,
            "p_cores": p_cores,
            "e_core_mask": e_core_mask,
            "total_cores": total_cores,
            "recommended_workers": recommended_workers,
        }
    except Exception:
        return _fallback_topology()


def pin_current_thread_ecores(e_cores_only: bool = True) -> bool:
    """Pins the current thread to E-cores at below-normal priority when running on a hybrid CPU."""
    if not e_cores_only or sys.platform != "win32":
        return False

    topo = detect_cpu_topology()
    if not topo["hybrid"] or not topo["e_core_mask"]:
        return False

    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_thread = kernel32.GetCurrentThread
        get_thread.restype = wintypes.HANDLE

        set_affinity = kernel32.SetThreadAffinityMask
        set_affinity.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
        set_affinity.restype = ctypes.c_size_t

        set_priority = kernel32.SetThreadPriority
        set_priority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        set_priority.restype = wintypes.BOOL

        hthread = get_thread()
        prev_mask = set_affinity(hthread, topo["e_core_mask"])
        set_priority(hthread, THREAD_PRIORITY_BELOW_NORMAL)
        return bool(prev_mask)
    except Exception:
        return False


def _set_process_affinity(handle: int, mask: int) -> None:
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    set_proc_affinity = kernel32.SetProcessAffinityMask
    set_proc_affinity.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    set_proc_affinity.restype = wintypes.BOOL
    set_proc_affinity(wintypes.HANDLE(handle), mask)


def run_subprocess_ecore(
    cmd: Union[Sequence[str], str],
    *,
    cwd: Optional[str] = None,
    e_cores_only: bool = True,
    check: bool = False,
    text: bool = True,
) -> subprocess.CompletedProcess:
    """Runs a subprocess pinned to E-cores at below-normal priority on Windows hybrid CPUs."""
    creationflags = (BELOW_NORMAL_PRIORITY_CLASS | getattr(subprocess, "CREATE_NO_WINDOW", 0)) if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        creationflags=creationflags,
    )

    if e_cores_only and sys.platform == "win32":
        topo = detect_cpu_topology()
        if topo["hybrid"] and topo["e_core_mask"]:
            try:
                _set_process_affinity(int(proc._handle), topo["e_core_mask"])
            except Exception:
                pass

    stdout, stderr = proc.communicate()
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


@functools.lru_cache(maxsize=1)
def _detect_compute_devices_cached() -> Dict[str, Any]:
    """Probes CPU topology and OpenVINO NPU / iGPU device availability once."""
    info = dict(detect_cpu_topology())
    openvino_devices: List[str] = []
    npu_available = False
    igpu_available = False
    dgpu_name: Optional[str] = None

    try:
        import openvino as ov

        core = ov.Core()
        openvino_devices = list(core.available_devices)
        npu_available = "NPU" in openvino_devices
        for dev in openvino_devices:
            if not (dev == "GPU" or dev.startswith("GPU.")):
                continue
            arch = ""
            name = ""
            try:
                arch = str(core.get_property(dev, "DEVICE_ARCHITECTURE") or "")
            except Exception:
                pass
            try:
                name = str(core.get_property(dev, "FULL_DEVICE_NAME") or "")
            except Exception:
                pass
            combined = f"{arch} {name}".lower()
            if any(tok in combined for tok in ("1002", "10de", "amd", "radeon", "nvidia", "geforce", "gfx")) and "intel" not in combined:
                if dgpu_name is None and name:
                    dgpu_name = name
            else:
                igpu_available = True
    except Exception:
        pass

    info["openvino_devices"] = openvino_devices
    info["npu_available"] = npu_available
    info["igpu_available"] = igpu_available
    if dgpu_name:
        info["dgpu_name"] = dgpu_name
    return info


_GPU_VENDORS = {0x10DE: "NVIDIA", 0x1002: "AMD", 0x1022: "AMD", 0x8086: "Intel"}


def list_gpu_adapters() -> List[Dict[str, Any]]:
    """Hardware DXGI adapters: [{"name", "vendor", "vendor_id", "vram_bytes"}]; [] when unknown.

    DedicatedVideoMemory is used instead of the registry because integrated GPUs report shared
    system memory there (an iGPU can show 11+ GB), while their dedicated memory stays small.
    """
    if sys.platform != "win32":
        return []

    class _Guid(ctypes.Structure):
        _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16),
                    ("d4", ctypes.c_ubyte * 8)]

    class _AdapterDesc1(ctypes.Structure):
        _fields_ = [("Description", ctypes.c_wchar * 128), ("VendorId", ctypes.c_uint),
                    ("DeviceId", ctypes.c_uint), ("SubSysId", ctypes.c_uint), ("Revision", ctypes.c_uint),
                    ("DedicatedVideoMemory", ctypes.c_size_t), ("DedicatedSystemMemory", ctypes.c_size_t),
                    ("SharedSystemMemory", ctypes.c_size_t), ("LuidLow", ctypes.c_uint32),
                    ("LuidHigh", ctypes.c_int32), ("Flags", ctypes.c_uint)]

    def _method(obj: ctypes.c_void_p, index: int, restype: Any, *argtypes: Any) -> Any:
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])

    dxgi_adapter_flag_software = 2
    # IID_IDXGIFactory1 {770aae78-f26f-4dba-a829-253c83d1b387}
    iid = _Guid(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
    try:
        dxgi = ctypes.WinDLL("dxgi")
        factory = ctypes.c_void_p()
        if dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) != 0 or not factory:
            return []
    except Exception:
        return []
    adapters: List[Dict[str, Any]] = []
    try:
        # vtable slots: IUnknown 0-2, IDXGIObject 3-6, IDXGIFactory 7-11, EnumAdapters1 12;
        # IDXGIAdapter 7-9, GetDesc1 10.
        enum_adapters1 = _method(factory, 12, ctypes.c_long, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))
        for index in range(16):
            adapter = ctypes.c_void_p()
            if enum_adapters1(factory, index, ctypes.byref(adapter)) != 0 or not adapter:
                break  # DXGI_ERROR_NOT_FOUND: no more adapters
            try:
                desc = _AdapterDesc1()
                get_desc1 = _method(adapter, 10, ctypes.c_long, ctypes.POINTER(_AdapterDesc1))
                if get_desc1(adapter, ctypes.byref(desc)) == 0 and not desc.Flags & dxgi_adapter_flag_software:
                    adapters.append({
                        "name": desc.Description.strip(),
                        "vendor": _GPU_VENDORS.get(int(desc.VendorId), "Other"),
                        "vendor_id": int(desc.VendorId),
                        "vram_bytes": int(desc.DedicatedVideoMemory),
                    })
            finally:
                _method(adapter, 2, ctypes.c_ulong)(adapter)
    except Exception:
        return adapters
    finally:
        _method(factory, 2, ctypes.c_ulong)(factory)
    return adapters


def detect_dedicated_vram_bytes() -> Optional[int]:
    """Largest dedicated VRAM of any hardware graphics adapter, or None when it can't be read."""
    sizes = [adapter["vram_bytes"] for adapter in list_gpu_adapters()]
    return max(sizes) if sizes else None


def detect_compute_devices() -> Dict[str, Any]:
    """Returns CPU topology and safely probes OpenVINO NPU / iGPU device availability."""
    info = dict(_detect_compute_devices_cached())
    info["openvino_devices"] = list(info["openvino_devices"])
    return info
