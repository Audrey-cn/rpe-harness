# Third-party notices

## License scope

From this revision, [MITNC-1.0](LICENSE) applies only to RPE-Harness's own code and original project materials where the maintainers can grant those rights. Copies obtained under the [previous MIT license](https://github.com/Audrey-cn/rpe-harness/blob/ef270c5c0bae4eb6e4b4989678525ac8383dd655/LICENSE) retain those terms.

- `src/rpe_harness/assets/identity.py` retains its MIT notice and the attribution to `progenitor-protocol` below.
- The Nous Research XLSX fixture in `tests/fixtures/skills/productivity/xlsx/` retains its MIT license and provenance.
- The two MIT examples retain their original terms. See `examples/capability-package.LICENSE` for `examples/capability-package/` and `examples/contract-plugin-package/LICENSE` for the installable plugin.
- Dependencies, external skill descriptions, third-party data and recorded outputs retain their own terms. Keep their notices and attribution.

The distribution metadata uses `LicenseRef-MITNC-1.0 AND MIT` because the archive contains separately licensed files. Each file keeps its applicable terms.

The distribution declares exactly two runtime dependencies in `pyproject.toml`: `cloudpickle` and `openpyxl` (`openpyxl` installs `et_xmlfile` transitively). `pytest`, `pytest-asyncio`, `PyYAML`, and `ruff` are optional development tools installed only with the `.[dev]` extra; they are not required at runtime.

## Runtime dependencies

### cloudpickle — BSD 3-Clause License

- Version constraint: `cloudpickle>=3,<4` (verified with 3.1.3)
- Source: <https://github.com/cloudpipe/cloudpickle>
- License: BSD 3-Clause

```text
This module was extracted from the `cloud` package, developed by
PiCloud, Inc.

Copyright (c) 2015, Cloudpickle contributors.
Copyright (c) 2012, Regents of the University of California.
Copyright (c) 2009 PiCloud, Inc. http://www.picloud.com.
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:
    * Redistributions of source code must retain the above copyright
      notice, this list of conditions and the following disclaimer.
    * Redistributions in binary form must reproduce the above copyright
      notice, this list of conditions and the following disclaimer in the
      documentation and/or other materials provided with the distribution.
    * Neither the name of the University of California, Berkeley nor the
      names of its contributors may be used to endorse or promote
      products derived from this software without specific prior written
      permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
"AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED
TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR
PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF
LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING
NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### openpyxl — MIT License

- Version constraint: `openpyxl>=3.1.5,<3.2` (verified with 3.1.5)
- Source: <https://foss.heptapod.net/openpyxl/openpyxl>
- License: MIT

```text
This software is under the MIT Licence
======================================

Copyright (c) 2010 openpyxl

Permission is hereby granted, free of charge, to any person obtaining a
copy of this software and associated documentation files (the
"Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be included
in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS
OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

### et_xmlfile — MIT License (transitive dependency of openpyxl)

- Installed automatically by `openpyxl` (verified with 2.0.0)
- Source: <https://foss.heptapod.net/openpyxl/et_xmlfile>
- License: MIT

```text
This software is under the MIT Licence
======================================

Copyright (c) 2010 openpyxl

Permission is hereby granted, free of charge, to any person obtaining a
copy of this software and associated documentation files (the
"Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be included
in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS
OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

## Adapted code from progenitor-protocol — MIT License

`src/rpe_harness/assets/identity.py` selectively adapts the canonical JSON,
public-key fingerprint, and RSA PKCS#1 v1.5 SHA256 signing/verification code
from [Audrey-cn/progenitor-protocol](https://github.com/Audrey-cn/progenitor-protocol),
`hatchery/stargate_identity.py`, pinned to commit
`84bc86e121aac5c71a53abc23189cc07e562b256`.

The port adds bounded input validation and explicit purpose-bound documents and
local policy. It does not import the original runtime, global identities,
key generation, or dynamic signature-scheme registration.

```text
MIT License

Copyright (c) 2026 Audrey (Audrey-cn)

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
