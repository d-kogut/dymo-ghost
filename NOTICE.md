# Notices

## Trademarks

DYMO®, LabelWriter® and DYMO Connect are trademarks of Sanford, L.P. (Newell Brands).
dymo-ghost is an independent project. It is not affiliated with, endorsed by or
supported by DYMO, Sanford, L.P. or Newell Brands. The names are used only to describe
compatibility. The emulator has to announce itself as "DYMO LabelWriter Wireless" on the
local network, because that is what the official app looks for.

## minlux/dymon (MIT)

<https://github.com/minlux/dymon> is included as a git submodule in `third_party/dymon`.
dymo-ghost builds on it in three ways:

- the LabelWriter Wireless protocol description (`protocol.md`, `doc/cmd_status.md`);
- the LabelWriter 450 output path in `dymoghost/backends.py`, a Python port of the
  `lw450flavor` code in `src/dymon/dymon.cpp` and `src/dymon/dymon_usb_linux.cpp`;
- the test fixtures `tests/fixtures/lww_desktop_*`, extracted from the packet captures in
  `doc/wireshark/`.

```
MIT License

Copyright (c) 2024 Manuel Heiß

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

## DYMO documentation and SDK

No DYMO code, binaries or documents are part of this repository. The protocol details
were taken from the publicly available LabelWriter 450 and LabelWriter 550 Technical
Reference manuals, which ship with dymon. The mDNS service type was taken from the
publicly available DYMO Connect SDK for Swift
(<https://github.com/dymosoftware/DCD-SDK-Swift-Sample>, MIT, © Sanford, L.P.).
The rest comes from observing network traffic between the official app and this emulator.
