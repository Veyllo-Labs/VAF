@echo off
rem VAF command shim: forwards to run_vaf.bat, which starts VAF in the Python of its own
rem environment. So `vaf <command>` works from any terminal once the install directory is
rem on the PATH, where install.ps1 puts it. Examples:
rem   vaf            -> starts the desktop app (tray + web UI)
rem   vaf update     -> checks for and applies a new VAF release
call "%~dp0run_vaf.bat" %*
