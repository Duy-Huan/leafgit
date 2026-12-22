---
name: ieee-math-notation
description: Enforce mathematical rigor, notation consistency, dimensional soundness, clean pseudocode, and asymptotic/hardware complexity analysis in IEEE Transactions and Conference papers. Invoke when drafting or auditing Methodology, Problem Formulation, or Theoretical Analysis sections.
---

# IEEE Mathematical Notation, Algorithms & Complexity

Ensure every mathematical formulation, algorithm, and complexity claim meets Q1–Q2 IEEE journal standards.

## 1. Global Notation Hierarchy

Establish and enforce one consistent typographic hierarchy across the entire manuscript (text, equations, tables, and figures):
- **Scalars:** Italic lowercase or uppercase ($x, y, N, K$).
- **Vectors:** Bold italic or bold upright lowercase ($\mathbf{x}, \boldsymbol{\theta}$). Specify column-vector default explicitly.
- **Matrices:** Bold upright uppercase ($\mathbf{X}, \mathbf{W}, \mathbf{H}$).
- **Tensors (order $\ge 3$):** Bold calligraphic uppercase ($\boldsymbol{\mathcal{X}}, \boldsymbol{\mathcal{T}}$).
- **Sets & Spaces:** Calligraphic uppercase ($\mathcal{S}, \mathcal{D}$) or blackboard bold ($\mathbb{R}, \mathbb{Z}, \mathbb{N}$).
- **Operators & Functions:** Upright roman for standard operators ($\min, \max, \arg\min, \exp, \log, \mathrm{Tr}, \mathrm{diag}, \mathrm{softmax}$). NEVER leave multi-letter operator names in math italic (`softmax` -> `\mathrm{softmax}`).
- **Nomenclature Table:** For notation-heavy Transactions papers, recommend a compact *Summary of Key Notations* table at the start of Section III.

## 2. Equation Punctuation & Variable Definition

1. **Grammatical Integration:** Treat displayed equations as part of the surrounding sentence. End equations with a comma `,` if followed by a `where` clause, or a period `.` if ending the sentence.
2. **Immediate Symbol Definition:** Define every newly introduced symbol immediately after its first equation in a `where ...` clause, including its domain and dimensions (e.g., `$\mathbf{X} \in \mathbb{R}^{M \times K}$`).
3. **Zero Symbol Overloading:** Never reuse the same symbol for two different quantities (e.g., $K$ for both kernel size and matrix inner dimension).
4. **IEEE Equation Referencing:** Number all referenced equations and cite them as `(\ref{eq:...})` — NEVER `Eq. (1)` or `Equation (1)` mid-sentence (use `Equation~(\ref{eq:...})` ONLY at the start of a sentence).
5. **Two-Column Wrapping:** Break long equations cleanly using `IEEEeqnarray` or `align` + `\begin{split}` so no equation overflows the single-column margin.

## 3. Dimensional & Mathematical Sanity Checks

Before finalizing any derivation:
- Verify inner dimensions match in all matrix/tensor products, Hadamard products ($\odot$), Kronecker products ($\otimes$), and summations.
- Verify summation/product bounds and index variables ($i, j, k, n$) are unambiguous and consistent.
- Explicitly state all assumptions (e.g., orthogonality, Lipschitz continuity, independence, boundary conditions) before invoking them in a derivation.

## 4. Pseudocode & Complexity Analysis

1. **Algorithm Blocks:** Present non-trivial procedures in `algorithm` / `algorithmic` (or `algorithm2e`) floats with explicit **Input**, **Output**, and inline complexity or equation cross-references (`(\ref{eq:...})`).
2. **Mandatory Complexity Subsection:** Whenever proposing a new algorithm, operator, or architecture, include a concise complexity analysis covering:
   - **Time Complexity:** Asymptotic bound $O(\cdot)$ in terms of problem dimensions, plus practical arithmetic cost (FLOPs/MACs) when relevant.
   - **Space Complexity:** Peak memory footprint (parameters + intermediate activations/buffers).
   - **Comparison:** Contrast asymptotic and practical complexity directly against the primary baseline.