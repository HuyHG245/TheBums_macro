# Connection Failed / Error 2 — additive working change

- Source baseline: v1.5.12 Reconnect Screen Verification Test Candidate.
- User's observed dialog: Connection Failed, Error Code 2, Cancel/Retry.
- User requested Cancel directly to Home or game detail. A verified Connection Failed heading plus complete Cancel/Retry row selects Cancel, with no Retry attempt or 30s stall wait. Other dialogs retain their recover-first policies, including legacy Error 256 override.
- Heading recognition is an additive structural/isolated glyph fallback. Original templates and model weights are unchanged. Both action labels must be verified; a partial row cannot authorize input. The navigator compares heading and row signature on fresh captures and during transitions, then uses the existing click and entry verification logic.
- Private screenshot retained only as a local regression fixture. Extracted heading/button glyphs and their resizes come from ONE incident, not independent samples. Code does not OCR Error Code 2; policy applies to the verified Connection Failed / Cancel+Retry layout, irrespective of numeric error code.
- Actual image and resized variants verified without OCR at 1919x1079, 1920x1080, 1366x768, 1280x720. Navigation exercised with simulated capture and click, not Windows gameplay.
- No ZIP export, version bump or GitHub update requested.
