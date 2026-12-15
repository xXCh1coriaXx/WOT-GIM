#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

void InitCustomAllocator();
void ShutdownCustomAllocator();

// Exposed for unit testing / micro-benchmarking
void* OptMalloc(size_t size);
void* OptCalloc(size_t count, size_t size);
void* OptRealloc(void* ptr, size_t newSize);
void  OptFree(void* ptr);
size_t OptMsize(void* ptr);
bool  IsOptAllocation(const void* ptr);
