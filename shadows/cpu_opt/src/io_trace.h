#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <stdint.h>
#include <stdio.h>

// IoTrace=1 (with RecordFrames=1): per frame, what the game spent on files, unpacking and large allocations.
// Diagnostic only. Nothing is hooked or allocated while it is off.
bool InitIoTrace(DWORD mainThreadId, size_t maxFrames);
void IoTraceFrame(size_t frame);  // at each Present: everything since the last one belongs to this frame
void IoTraceCsvHeader(FILE* csv);
void IoTraceCsvRow(FILE* csv, size_t frame, double msPerCycle);
// Names of the files a long frame touched, into the log. Frames must come in order.
void IoTraceLogFrame(uint64_t frame, uint64_t startQpc, uint64_t endQpc, double frameMs, double msPerCycle);
