@echo off
rem Rust needs dlltool for Windows imports and its GNU toolchain ships one that does not work alone. Zig has one that does.
zig dlltool %*
