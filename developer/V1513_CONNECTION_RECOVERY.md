# v1.5.13 Connection Recovery & CODES Hover — source test candidate

- Baseline: distributed v1.5.12. Includes both unexported working changes: Connection Failed heading/Cancel-first verified pair policy and optional real CODES hover appearance. Legacy OpenCV paths, state verification, fast click, existing test buttons, gameplay and AI model weights are preserved.
- Source of new samples: one Error 2 incident and two menu screenshots from the user. Full screenshots are local private fixtures; only the isolated recognition assets are distributed. Resized samples from the same incident are not independent validation.
- Connection Failed is classified by verified heading and complete Cancel/Retry pair, not numeric error code OCR. Cancel is followed by existing verified navigation. Other dialog policies are unchanged.
- Real CODES hover fallback is bounded to the central menu; rejects competing matches. Generate and private input are verified in the left panel. No change to click dispatch.
- Offline regression in Python 3.13.5, OpenCV 4.13.0: 295 passed / 3 skipped in 14.19 s and 333 passed / 5 skipped in 18.02 s, both exit code 0; 628 passed, 8 skipped, 0 failed. Local private fixtures and THEBUMS_CODES_SCREENSHOTS were enabled. Tests ran before version metadata/documentation bump; archive integrity and syntax verified separately.
- Windows real mouse input, real network recovery, overnight sessions and EXE build remain unverified. No GitHub update.
