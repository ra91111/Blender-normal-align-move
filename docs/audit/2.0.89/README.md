# Normal Align 2.0.89 audit — 2026-12-15

Candidate installation ZIP SHA-256: `22d35fbfca2ed51128a9db2e875d2913c5827083b5a8d8d79ea327f4d366558c`.
Production Python files match the original distribution. No functional code change or version bump was made. This is a repository/test update.

## Executed on Blender 5.3.0 Linux x64 (02f0899d78e3)

- 71 static tests passed; the diagnostic messages in the static log are intentional simulated failure paths.
- Official extension validation, clean installation, reinstall, and 2.0.87 to 2.0.89 upgrade with saved settings passed.
- Three enable/disable cycles passed without registration or migration timer leaks.
- Affine suite passed with real meshes: post-stack geometry, shape keys, linked meshes, custom normals, UVs, Auto/Safe/Keep commit modes, pinned stack order and cancellation. The original pinned-order test assumption was corrected to capture Blender's observed order before starting the add-on operation.
- Visibility recovery in and after leaving Edit Mode, and native Reset All with locked location/delta preservation passed.
- 540 installed Object Mode operator executions and 540 Edit Mode solver calculations passed for five source grab modes, seven alignment presets (nine axis variants), opposite contact and full rotation locks. Real input geometry was used, but source/target hit data were supplied directly rather than mouse-picked.
- All five Flip Pivot modes passed (10 operator calls). Real multi-object Reset All with Euler, quaternion and axis-angle passed. A 66,564-vertex mesh transform preserved topology and expected coordinates.
- Actual graphical Blender via Xvfb/llvmpipe: Object/Edit tool activation, regular/Fast Transform Studio and MatCap preview drawing and source visibility restoration, and slide shader compilation passed.
- Actual directly invoked Bounding Box modal operator with X11 input: X opposite contact, Z quarter-turn, release with offset, and Esc rollback passed.

## Open findings / limitations

1. Blender 4.5.0 was unavailable locally. DNS resolution for the official download server failed. Do not mark the minimum-version compatibility test passed until the 4.5 suite executes successfully.
2. Initial workspace `CLICK_DRAG` dispatch did not occur in the virtual display with either Blender simulated events or native X11 input, despite registered keymaps and successful source ray picking. This is an unresolved interaction test, not proof of a product defect. The modal operator passed when explicitly invoked. Test actual direct grab (selected/unselected), all Edit Mode/slide drags, F9/undo and cage handles manually on a desktop.
3. A software OpenGL renderer is not a substitute for NVIDIA/AMD/Intel driver-specific or Windows performance testing. The measured BMesh update is not total interactive or undo latency.
4. Internal `component.VERSION` still reads 2.0.88 although the manifest and public version are 2.0.89; that constant has no other references in the current component module. Cosmetic maintenance item, not a confirmed runtime defect.
5. The supplied source audit and targeted search did not identify networking, subprocess or dynamic code execution in the production Python modules. This is not a comprehensive third-party security certification.

The GitHub workflow gates creation of a verified artifact and draft release on static and both Blender matrix jobs. It has not been run on GitHub in this session. A maintainer can bypass this workflow by publishing manually, so use branch protection and the verified artifact for releases.
