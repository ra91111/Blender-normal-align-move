## 2.0.67 — Custom normal scaling support

- Allow exact face-oriented Object Mode scaling on meshes with custom normals.
- Transform saved corner normals by the inverse transpose of the mesh residual, without accumulating normal drift during dragging.
- Permit Weighted Normal and Normal Edit modifiers; retain safeguards for other enabled modifiers, shape keys and children.
- Identify the specific blocker in scale warnings.
- Keep existing face orientation, cage anchors and cancellation behavior.
- Static syntax and mathematical checks only; live Blender testing outstanding.
