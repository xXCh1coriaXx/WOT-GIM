#!/usr/bin/env python3
"""
hw_compute.py - Hardware compute topology, E-core affinity pinning, and device discovery.

Detects Intel hybrid P-core / E-core topology on Windows via GetLogicalProcessorInformationEx,
pins worker threads and subprocesses to E-cores at below-normal priority so P-cores stay
responsive, and enumerates DXGI adapters.
"""

from __future__ import annotations

import ctypes
import functools
import os
import subprocess
import sys
import threading
from typing import Any, Sequence, Union

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
THREAD_PRIORITY_BELOW_NORMAL = -1
RELATION_PROCESSOR_CORE = 0
ERROR_INSUFFICIENT_BUFFER = 122

_KERNEL32_LOCK = threading.Lock()
_KERNEL32_MOD: Any = None


def get_kernel32() -> Any:
    """Return ctypes WinDLL('kernel32') with argtypes/restype initialized once under a lock."""
    global _KERNEL32_MOD
    with _KERNEL32_LOCK:
        if _KERNEL32_MOD is None:
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetLogicalProcessorInformationEx.argtypes = [
                wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
            ]
            k32.GetLogicalProcessorInformationEx.restype = wintypes.BOOL
            k32.GetCurrentThread.argtypes = []
            k32.GetCurrentThread.restype = wintypes.HANDLE
            k32.GetCurrentProcess.argtypes = []
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.GetProcessAffinityMask.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t),
            ]
            k32.GetProcessAffinityMask.restype = wintypes.BOOL
            k32.SetThreadAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
            k32.SetThreadAffinityMask.restype = ctypes.c_size_t
            k32.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
            k32.SetThreadPriority.restype = wintypes.BOOL
            k32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
            k32.SetProcessAffinityMask.restype = wintypes.BOOL
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            _KERNEL32_MOD = k32
        return _KERNEL32_MOD


def _fallback_topology() -> dict[str, Any]:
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
def detect_cpu_topology() -> dict[str, Any]:
    """Detects hybrid CPU P-core / E-core topology on Windows via GetLogicalProcessorInformationEx."""
    if sys.platform != "win32":
        return _fallback_topology()

    try:
        from ctypes import wintypes

        kernel32 = get_kernel32()
        get_lpi = kernel32.GetLogicalProcessorInformationEx

        buf_len = wintypes.DWORD(0)
        ok = get_lpi(RELATION_PROCESSOR_CORE, None, ctypes.byref(buf_len))
        if not ok and ctypes.get_last_error() != ERROR_INSUFFICIENT_BUFFER:
            return _fallback_topology()

        buf = (ctypes.c_ubyte * buf_len.value)()
        if not get_lpi(RELATION_PROCESSOR_CORE, buf, ctypes.byref(buf_len)):
            return _fallback_topology()

        raw = bytes(buf[: buf_len.value])
        core_entries: list[tuple[int, list[int]]] = []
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
                lp_indices: list[int] = []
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
    """Lowers the current thread's priority and, on a hybrid CPU, pins it to the E-cores.

    CPUs without E-cores get the lower priority alone, so the PC stays responsive there too.
    """
    if not e_cores_only or sys.platform != "win32":
        return False

    topo = detect_cpu_topology()
    try:
        kernel32 = get_kernel32()
        hthread = kernel32.GetCurrentThread()
        if topo["hybrid"] and topo["e_core_mask"]:
            if not kernel32.SetThreadAffinityMask(hthread, topo["e_core_mask"]):
                return False
        return bool(kernel32.SetThreadPriority(hthread, THREAD_PRIORITY_BELOW_NORMAL))
    except Exception:
        return False


def _set_process_affinity(handle: int, mask: int) -> None:
    from ctypes import wintypes

    kernel32 = get_kernel32()
    kernel32.SetProcessAffinityMask(wintypes.HANDLE(handle), mask)


def run_subprocess_ecore(
    cmd: Union[Sequence[str], str],
    *,
    cwd: str | None = None,
    e_cores_only: bool = True,
    check: bool = False,
    text: bool = True,
) -> subprocess.CompletedProcess:
    """Runs a subprocess pinned to E-cores at below-normal priority on Windows hybrid CPUs."""
    creationflags = (BELOW_NORMAL_PRIORITY_CLASS | getattr(subprocess, "CREATE_NO_WINDOW", 0)) if sys.platform == "win32" else 0
    with subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        creationflags=creationflags,
    ) as proc:
        try:
            if e_cores_only and sys.platform == "win32":
                topo = detect_cpu_topology()
                if topo["hybrid"] and topo["e_core_mask"]:
                    try:
                        _set_process_affinity(int(proc._handle), topo["e_core_mask"])
                    except Exception:
                        pass
            stdout, stderr = proc.communicate()
        except BaseException:
            proc.kill()
            raise
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, cmd, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


_GPU_VENDORS = {0x10DE: "NVIDIA", 0x1002: "AMD", 0x1022: "AMD", 0x8086: "Intel"}


# ctypes caches pointer and callback types by class identity across adapter refreshes.
class _Guid(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16), ("d3", ctypes.c_uint16),
                ("d4", ctypes.c_ubyte * 8)]


class _AdapterDesc1(ctypes.Structure):
    _fields_ = [("Description", ctypes.c_wchar * 128), ("VendorId", ctypes.c_uint),
                ("DeviceId", ctypes.c_uint), ("SubSysId", ctypes.c_uint), ("Revision", ctypes.c_uint),
                ("DedicatedVideoMemory", ctypes.c_size_t), ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t), ("LuidLow", ctypes.c_uint32),
                ("LuidHigh", ctypes.c_int32), ("Flags", ctypes.c_uint)]


@functools.lru_cache(maxsize=1)
def list_gpu_adapters() -> list[dict[str, Any]]:
    """Hardware DXGI adapters: [{"index", "name", "vendor", "vendor_id", "vram_bytes", "driver"}]; [] when unknown.

    DedicatedVideoMemory is used instead of the registry because integrated GPUs report shared
    system memory there (an iGPU can show 11+ GB), while their dedicated memory stays small.
    """
    if sys.platform != "win32":
        return []

    def _method(obj: ctypes.c_void_p, index: int, restype: Any, *argtypes: Any) -> Any:
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])

    dxgi_adapter_flag_software = 2
    # IID_IDXGIDevice {54ec77fa-1377-44e6-8c32-88fd5f44c84c}: CheckInterfaceSupport returns the UMD driver version.
    iid_dxgi_device = _Guid(0x54EC77FA, 0x1377, 0x44E6, (ctypes.c_ubyte * 8)(0x8C, 0x32, 0x88, 0xFD, 0x5F, 0x44, 0xC8, 0x4C))
    # IID_IDXGIFactory1 {770aae78-f26f-4dba-a829-253c83d1b387}
    iid = _Guid(0x770AAE78, 0xF26F, 0x4DBA, (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
    try:
        dxgi = ctypes.WinDLL("dxgi")
        factory = ctypes.c_void_p()
        if dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) != 0 or not factory:
            return []
    except Exception:
        return []
    adapters: list[dict[str, Any]] = []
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
                    umd = ctypes.c_int64()
                    check = _method(adapter, 9, ctypes.c_long, ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_int64))
                    v = umd.value if check(adapter, ctypes.byref(iid_dxgi_device), ctypes.byref(umd)) == 0 else 0
                    # D3D12CreateDevice with a null output pointer checks support without creating a device.
                    iid_device = _Guid(0x189819F1, 0x1DB6, 0x4B57, (ctypes.c_ubyte * 8)(
                        0xBE, 0x54, 0x18, 0x21, 0x33, 0x9B, 0x85, 0xF7))
                    try:
                        dx12 = ctypes.windll.d3d12.D3D12CreateDevice(
                            adapter, 0xB000, ctypes.byref(iid_device), None) >= 0
                    except (AttributeError, OSError):
                        dx12 = False
                    adapters.append({
                        "dx12": dx12,
                        "integrated": desc.DedicatedVideoMemory < 2**30,
                        "index": index,  # DXGI enumeration order = DirectML device_id
                        "name": desc.Description.strip(),
                        "vendor": _GPU_VENDORS.get(int(desc.VendorId), "Other"),
                        "vendor_id": int(desc.VendorId),
                        "vram_bytes": int(desc.DedicatedVideoMemory),
                        "shared_bytes": int(desc.SharedSystemMemory),
                        "driver": ".".join(str(v >> sh & 0xFFFF) for sh in (48, 32, 16, 0)) if v else "",
                    })
            finally:
                _method(adapter, 2, ctypes.c_ulong)(adapter)
    except Exception:
        return adapters
    finally:
        _method(factory, 2, ctypes.c_ulong)(factory)
    return adapters


def detect_dedicated_vram_bytes() -> int | None:
    """Largest dedicated VRAM of any hardware graphics adapter, or None when it can't be read."""
    sizes = [adapter["vram_bytes"] for adapter in list_gpu_adapters()]
    return max(sizes) if sizes else None


def detect_compute_devices(upscale_mode="ai", gpu_id=None) -> dict[str, Any]:
    info = dict(detect_cpu_topology())
    info["gpus"] = list_gpu_adapters()
    info["directml"] = directml_status(upscale_mode, gpu_id)
    return info


def directml_status(upscale_mode="ai", gpu_id=None) -> dict[str, Any]:
    """DirectML readiness, never cached: installing the wheel or models must show without a restart."""
    try:
        from textures.scripts import dml_upscaler

        return dml_upscaler.status(upscale_mode, gpu_id)
    except Exception as exc:
        return {"ready": False, "gpu": None, "reason": f"DirectML check failed: {exc}"}
