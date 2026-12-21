---
name: ieee-tikz-architecture-layout
description: Structural layout, relative positioning, orthogonal edge routing, layered grouping, and 3D tensor/block geometry rules for IEEE Q1 TikZ system and neural architecture diagrams. Eliminates coordinate collisions, text overflow, and spaghetti arrows.
---

# IEEE Q1 TikZ Architecture & Layout Engineering

Construct deterministic, collision-free system pipelines, hardware/software block diagrams, and neural/tensor architecture diagrams using declarative TikZ layout primitives.

## 1. Declarative Positioning (Anti-Collision Rule)

- **Required Libraries:** Load `positioning`, `calc`, `fit`, `backgrounds`, `arrows.meta`, and `matrix` (plus `3d` when rendering volumetric tensors).
- **Ban Brittle Absolute Coordinates:** NEVER place diagram blocks using manual `(x, y)` guesses. Anchor every block relative to existing nodes (`right=of ...`, `below=of ...`, `matrix of nodes`) with explicit global `node distance=<v> and <h>`.
- **Controlled Text Wrapping:** Assign explicit `text width`, `align=center`, and `minimum height` to multi-line nodes inside `\tikzset` style classes so sibling blocks share identical heights/widths and never overflow their borders.
- **Coordinate Anchors (`\coordinate`):** Use named midpoint coordinates (`($(a.east)!0.5!(b.west)$)`) to align branching buses, split/merge junctions, and vertical column guides.

## 2. Orthogonal Routing & Edge Hygiene

- **Manhattan Routing Default:** Route inter-block connections orthogonally using `-|`, `|-`, and explicit offset waypoints (`++(0, -0.4cm)`). Avoid arbitrary diagonal arrows unless representing explicit cross-attention, skip-connection diagonals, or geometric projections.
- **Zero-Crossing Policy:** NEVER allow an arrow line to pass behind or across a text label or unrelated block. When crossing is topologically unavoidable, route around the perimeter via named gutter channels or render a clean visual bridge (`preaction={draw=white, line width=2.2pt}`).
- **Parallel Port Distribution:** When multiple arrows enter or exit the same face of a block, offset anchor points symmetrically (e.g., `([yshift=4pt]blk.east)` and `([yshift=-4pt]blk.east)`) rather than stacking arrowheads onto one point.
- **Edge Label Placement:** Position annotations cleanly off the stroke (`above`, `below`, `midway, fill=white, inner sep=1.2pt`) with zero overlap against adjacent nodes.

## 3. Visual Hierarchy & Multi-Stage Grouping

- **Directional Clarity:** Enforce a single dominant reading direction — Left-to-Right (preferred for wide `figure*` pipelines) or Top-to-Bottom (preferred for single-column `figure` workflows).
- **Layered Stage Containers:** Wrap logical subsystems using `\begin{pgfonlayer}{background}` and `fit=(n1)(n2)...` with generous uniform padding (`inner sep=6pt`–`8pt`) and a top-left or top-center stage title anchored cleanly outside the inner nodes' bounding boxes.
- **Shared Legend Strip:** When color/border styles encode semantic roles (e.g., frozen vs. trainable, existing vs. proposed, CPU vs. GPU), place a single compact horizontal legend cleanly along the top or bottom border with balanced margins.

## 4. Volumetric / 3D Tensor & Layered Module Craft

When depicting multi-dimensional tensors, feature cubes, or stacked layers:
- Define reusable parametric `\pic` definitions (parameters: width, height, depth, fill color, label) rather than duplicating raw `\draw` faces.
- Use a consistent oblique/isometric projection angle across the entire figure (e.g., fixed depth vector `(0.35, 0.25)`), shading front, top, and side faces systematically (`color!18`, `color!28`, `color!38`) to create subtle depth without dark muddy fills.
- Annotate tensor dimensions cleanly outside the cube edges using double-headed dimension ticks (`<->`, `0.45pt`) rather than cramming dimension strings inside narrow slices.