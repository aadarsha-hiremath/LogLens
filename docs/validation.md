# Validation and measurement scope

LogLens 0.1.0 was verified on Windows 11 x64 with CPython 3.14.7 and a pinned PySide6-Essentials and shiboken6 pair at 6.12.1. The runtime package tested during redevelopment matches the Python implementation in this source tree. The release distributes source and the licensed font assets.

| Area | Result and scope |
| --- | --- |
| Regressions | The same 76 tests passed with native Windows Qt and offscreen Qt. The native dialog workflow separately exercised the real file pickers. |
| Evidence | GUI and CLI produced the same metadata-only package for the checkout fixture. Verification accepted the exact captures, rejected changed and missing sources and invalid packages, and recovered after rebinding. Cancellation and destination protection checks covered failure and preservation of prior output. |
| Offline and privacy | The clean standard-user trial installed and ran the tested package from pinned local inputs. A separate Windows trace covered staged installation and the synthetic workload tree. TCP and UDP controls registered before and after the run. It recorded zero attributed TCP/IP events and zero reported trace losses for 35 tracked process starts. This observation is bounded to the traced providers, process tree, and interval. Separate account testing covered scratch access. |
| Accessibility | Native keyboard, visible focus and Windows display and text settings were exercised. The owner reported a successful Windows Narrator walkthrough at 100% and 200% application text. Detailed speech observations cover part of the 100% run. |
| Human handoff | The owner attested that the two-person synthetic exercise passed. Independent inspection of the human-generated package and recipient record was deferred. Automated package and replay evidence remains independently checked. |

## Performance

The measured reference was Windows 11 Home x64 build 26300, Intel Core i7-14650HX, 16 GiB RAM, WD PC SN5000S NVMe with NTFS, CPython 3.14.7, SQLite 3.50.4, and Qt 6.12.1. The machine used a high-performance power profile. The desktop remained active and no OS cache flush or controlled idle period was used.

| Seeded input | Import median | Exact trace p95 | Scoped Find p95 | Broad Find median | Sum of process working-set peaks |
| --- | ---: | ---: | ---: | ---: | ---: |
| 256 MiB | 7.288 s | 199.732 ms | 416.282 ms | 1.045 s | 212.04 MiB |
| 2 GiB | 43.449 s | 151.019 ms | 1,145.441 ms | 9.989 s | 213.85 MiB |

Import measures five fresh processes through the first usable result. Generation and user time are excluded. The 2 GiB import replaced a resident 256 MiB incident. The conservative sum of per-process peaks can exceed the largest simultaneous sampled working set. Pivot and scoped Find use 20 warm runs. Broad Find uses five trials. The scored timing, scratch, memory and cancellation ceilings passed.

A diagnostic measured a 699 ms first-use GUI text assignment. A separate supplemental run recorded a 1.038 s unattributed event-loop gap. Cancellation acknowledgment met its separate budget. These measurements describe the seeded workflows on the reference machine.

Production parser fit, a larger usability study and the configured lnav comparison were deferred. The tested parser behavior covers the two documented input contracts and synthetic fixtures.
