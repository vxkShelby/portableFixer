# Third-party notices

PortableFix is licensed under the MIT License (full text at the end of this
file and in `LICENSE` in the source repository,
https://github.com/vxkShelby/portableFixer). It ships, bundles or downloads
the third-party components below. Each stays under its own licence; the MIT
License does not change their terms.

This file lives in `Vendor\` so that it ships in the portable zip and the
installer next to the files it describes.

## Shipped in `Vendor\`

| Component | Version | Licence | Source |
|---|---|---|---|
| LibreHardwareMonitorLib (`Vendor\LibreHardwareMonitor\LibreHardwareMonitorLib.dll`) | 0.9.6 | MPL-2.0 (text: `Vendor\LibreHardwareMonitor\LICENSE.txt`) | https://github.com/LibreHardwareMonitor/LibreHardwareMonitor |
| System.Buffers, System.Memory, System.Numerics.Vectors, System.Runtime.CompilerServices.Unsafe, System.Threading.Tasks.Extensions (`Vendor\LibreHardwareMonitor\`) | 4.6.x / 6.1.x | MIT (.NET Foundation and Contributors) | https://github.com/dotnet/maintenance-packages |
| Sora font, Bold and SemiBold (`Vendor\Fonts\`) | - | SIL Open Font License 1.1 (text: `Vendor\Fonts\OFL.txt`) | https://github.com/sora-xor/sora-font |

The LibreHardwareMonitor DLLs are shipped unmodified, as published by
their projects. The source code of LibreHardwareMonitorLib (MPL-2.0
"Covered Software") is available at the link above, at the tag matching
the version.

## Bundled inside `App\PortableFix.exe`

The exe is a PyInstaller onefile build. At start it unpacks the Python
runtime and the libraries below into a temporary folder and loads them as
separate files (DLLs and Python modules); nothing is statically linked into
PortableFix's own code.

| Component | Version | Licence | Source |
|---|---|---|---|
| CPython | 3.12 | PSF-2.0 | https://www.python.org/downloads/source/ |
| PySide6-Essentials (Qt for Python) and the Qt 6 libraries it contains | 6.12.1 | LGPL-3.0-only (also offered as GPL-2.0/GPL-3.0) | https://code.qt.io/cgit/pyside/pyside-setup.git/ , https://download.qt.io/official_releases/QtForPython/ , Qt sources: https://download.qt.io/official_releases/qt/ |
| shiboken6 | 6.12.1 | LGPL-3.0-only (also offered as GPL-2.0/GPL-3.0) | https://code.qt.io/cgit/pyside/pyside-setup.git/ |
| pywin32 | 312 | PSF-2.0 | https://github.com/mhammond/pywin32 |
| PyYAML | 6.0.5 | MIT | https://github.com/yaml/pyyaml |
| pythonnet | 3.2.1 | MIT | https://github.com/pythonnet/pythonnet |
| clr-loader | 0.3.1 | MIT | https://github.com/pythonnet/clr-loader |
| PyNaCl | 1.6.2 | Apache-2.0 | https://github.com/pyca/pynacl |
| libsodium (inside PyNaCl) | - | ISC | https://github.com/jedisct1/libsodium |
| cffi | 2.1.1 | MIT-0 (as declared on PyPI) | https://github.com/python-cffi/cffi |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| PyInstaller bootloader | 6.22.3 | GPL-2.0-or-later with the PyInstaller bootloader exception, which allows distributing the built exe under any licence | https://github.com/pyinstaller/pyinstaller |

Exact versions are pinned in `requirements.txt` and `requirements-build.lock`
in the source repository. Windows system libraries (for example the
Microsoft Visual C++ runtime that Python needs) are part of the operating
system platform.

### Qt and PySide6 under the LGPL-3.0

PortableFix uses Qt and PySide6 unmodified, as published on PyPI, under
the GNU Lesser General Public License version 3
(https://www.gnu.org/licenses/lgpl-3.0.html, with the GPL-3.0 it builds on:
https://www.gnu.org/licenses/gpl-3.0.html). The Qt and PySide6 libraries
are loaded at run time as separate DLLs and Python extension modules, which
the user can replace:

- **Source of the Qt and PySide6 code used:** the links in the table
  above; take version 6.12.1.
- **Run with your own Qt/PySide6:** run PortableFix from source
  (`python main.py`, see the README) in a Python environment where you
  installed your own or a modified build of PySide6 instead of the pinned
  one.
- **Build your own exe with it:** the whole PortableFix source and the
  build scripts are public (`scripts\build.ps1`, `scripts\PortableFix.spec`).
  Install your PySide6 build in the build environment and run the build;
  the resulting exe bundles your Qt/PySide6 instead.
- Nothing in PortableFix prevents this, and its licence (MIT) allows
  modifying it and reverse engineering it for debugging such changes.

## Downloaded on request, not shipped

| Component | Licence | Source | When |
|---|---|---|---|
| PawnIO driver installer (`PawnIO_setup.exe`) | GPL-2.0-or-later (with its own linking exception) | https://github.com/namazso/PawnIO (releases: https://github.com/namazso/PawnIO.Setup) | Only when the technician runs the M21 action that installs it. PortableFix downloads the official signed installer from the PawnIO releases page, checks its Authenticode signature and runs it; it does not redistribute or modify PawnIO. LibreHardwareMonitorLib talks to the installed driver through its device I/O control interface. |

Other actions can install software through `winget` or Windows features;
those packages come from their publishers under their own licences and are
not part of PortableFix.

## PortableFix licence (MIT)

```
MIT License

Copyright (c) 2026 vxkShelby

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
