---
name: Precision Industrial Slate
colors:
  surface: '#f8f9ff'
  surface-dim: '#cbdbf5'
  surface-bright: '#f8f9ff'
  surface-container-lowest: '#ffffff'
  surface-container-low: '#eff4ff'
  surface-container: '#e5eeff'
  surface-container-high: '#dce9ff'
  surface-container-highest: '#d3e4fe'
  on-surface: '#0b1c30'
  on-surface-variant: '#40474f'
  inverse-surface: '#213145'
  inverse-on-surface: '#eaf1ff'
  outline: '#707881'
  outline-variant: '#c0c7d1'
  surface-tint: '#006399'
  primary: '#00507d'
  on-primary: '#ffffff'
  primary-container: '#0369a1'
  on-primary-container: '#cbe4ff'
  inverse-primary: '#94ccff'
  secondary: '#006398'
  on-secondary: '#ffffff'
  secondary-container: '#5bb8fe'
  on-secondary-container: '#00476e'
  tertiary: '#444c62'
  on-tertiary: '#ffffff'
  tertiary-container: '#5c647a'
  on-tertiary-container: '#dae1fc'
  error: '#ba1a1a'
  on-error: '#ffffff'
  error-container: '#ffdad6'
  on-error-container: '#93000a'
  primary-fixed: '#cde5ff'
  primary-fixed-dim: '#94ccff'
  on-primary-fixed: '#001d32'
  on-primary-fixed-variant: '#004b74'
  secondary-fixed: '#cce5ff'
  secondary-fixed-dim: '#93ccff'
  on-secondary-fixed: '#001d31'
  on-secondary-fixed-variant: '#004b73'
  tertiary-fixed: '#dae2fd'
  tertiary-fixed-dim: '#bec6e0'
  on-tertiary-fixed: '#131b2e'
  on-tertiary-fixed-variant: '#3f465c'
  background: '#f8f9ff'
  on-background: '#0b1c30'
  surface-variant: '#d3e4fe'
typography:
  display-lg:
    fontFamily: Inter
    fontSize: 32px
    fontWeight: '700'
    lineHeight: 40px
    letterSpacing: -0.02em
  display-lg-mobile:
    fontFamily: Inter
    fontSize: 26px
    fontWeight: '700'
    lineHeight: 32px
    letterSpacing: -0.01em
  headline-lg:
    fontFamily: Inter
    fontSize: 24px
    fontWeight: '600'
    lineHeight: 32px
    letterSpacing: -0.015em
  headline-md:
    fontFamily: Inter
    fontSize: 20px
    fontWeight: '600'
    lineHeight: 28px
    letterSpacing: -0.01em
  headline-sm:
    fontFamily: Inter
    fontSize: 16px
    fontWeight: '600'
    lineHeight: 24px
    letterSpacing: 0em
  body-lg:
    fontFamily: Inter
    fontSize: 15px
    fontWeight: '400'
    lineHeight: 22px
    letterSpacing: 0em
  body-md:
    fontFamily: Inter
    fontSize: 13px
    fontWeight: '400'
    lineHeight: 18px
    letterSpacing: 0em
  body-sm:
    fontFamily: Inter
    fontSize: 12px
    fontWeight: '400'
    lineHeight: 16px
    letterSpacing: 0.01em
  code-md:
    fontFamily: JetBrains Mono
    fontSize: 13px
    fontWeight: '500'
    lineHeight: 18px
    letterSpacing: -0.01em
  code-sm:
    fontFamily: JetBrains Mono
    fontSize: 11px
    fontWeight: '500'
    lineHeight: 14px
    letterSpacing: 0em
  label-md:
    fontFamily: JetBrains Mono
    fontSize: 12px
    fontWeight: '600'
    lineHeight: 16px
    letterSpacing: 0.03em
  label-sm:
    fontFamily: JetBrains Mono
    fontSize: 10px
    fontWeight: '600'
    lineHeight: 12px
    letterSpacing: 0.05em
rounded:
  sm: 0.125rem
  DEFAULT: 0.25rem
  md: 0.375rem
  lg: 0.5rem
  xl: 0.75rem
  full: 9999px
spacing:
  gutter: 1rem
  gutter-compact: 0.5rem
  margin: 1rem
  margin-expanded: 1.5rem
  space-xs: 0.25rem
  space-sm: 0.375rem
  space-md: 0.75rem
  space-lg: 1.25rem
  space-xl: 1.75rem
---

## Brand & Style

This design system is engineered for industrial reliability, high-density telemetry, and rapid document interrogation in plant environments. Designed for manufacturing engineers, reliability technicians, and operations directors, the interface prioritizes immediate clarity, strict data hierarchy, and operational confidence under demanding conditions.

The visual style blends **Technical Minimalism** with **Industrial Instrument Design**:
- High-contrast structural boundaries replace decorative blurs.
- Visual density allows simultaneous inspection of schematics, technical manuals, machine telemetry, and citation-backed LLM responses.
- Utilitarian precision governs every element: zero fluff, purposeful borders, and strictly coded status signifiers.

## Colors

The palette draws directly from industrial control consoles, precision engineering blueprints, and high-legibility status indicators. Both light and dark modes are strictly calibrated for 4.5:1+ contrast ratios across all interactive and informative states.

### Core Tokens
- **Primary (`#0369a1`)**: Industrial Cobalt. Applied to primary CTAs, active query focus states, and direct document citations.
- **Secondary (`#0284c7`)**: Steel Cyan. Used for active tabs, selected schematic bounding boxes, and subtle structural indicators.
- **Tertiary / Base Dark (`#0f172a`)**: Deep Technical Slate. Acts as the primary dark frame background and top-tier navigation anchor.
- **Neutral (`#64748b`)**: Slate Gray. Used for non-critical metadata, disabled states, unread technical specs, and inactive tooling.

### Status Palette
- **Processing / Pending (`#d97706`)**: Amber. Dedicated to ingestion pipelines, OCR parsing, and async engine queries.
- **Verified / Success (`#16a34a`)**: Industrial Emerald. Indicates grounded citations, validated tolerances, and online telemetry feeds.
- **Halted / Warning (`#dc2626`)**: Technical Crimson. Indicates parse errors, safety non-compliance alerts, and out-of-spec parameters.

### Surface Tokens
- **Light Theme**:
  - Root Canvas: `#f8fafc`
  - Panel / Surface: `#ffffff`
  - High-Density Table / Row Hover: `#f1f5f9`
  - Structural Border: `#e2e8f0`
  - Strong Divider: `#cbd5e1`
  - Base Typography: `#1e293b`
  - Muted Typography: `#64748b`

- **Dark Theme**:
  - Root Canvas: `#0f172a`
  - Panel / Surface: `#1e293b`
  - High-Density Table / Row Hover: `#243248`
  - Structural Border: `#334155`
  - Strong Divider: `#475569`
  - Base Typography: `#f8fafc`
  - Muted Typography: `#94a3b8`

## Typography

Typography balances rapid scanning and microscopic inspection:
- **Inter** handles narrative contexts, conversational Q&A threads, document content, and interactive controls.
- **JetBrains Mono** handles all technical serial numbers, component tags, coordinate indices, citations (e.g., `DOC-SEC-4.2`), page counters, and raw machine telemetry.

### Typographic Rules
- All uppercase metadata chips and table header captions must use `label-sm` or `label-md` with tabular numerals enabled (`font-variant-numeric: tabular-nums`).
- Technical document excerpts in conversational views employ `body-md` with strict line clamping when unexpanded.
- Strict line-height compression minimizes dead space while avoiding descender collisions.

## Layout & Spacing

The layout philosophy follows a **Dense Split-Workbench System**. Manufacturing operators work with multi-pane arrangements: PDF Viewer / Engineering Schematic on the left (or dominant pane), conversational diagnostic feed on the right, and a persistent equipment context drawer.

### Layout Mechanics
- **Grid Architecture**: 12-column variable fluid grid with a locked minimum sidebar width of 280px and persistent document viewer min-width of 480px.
- **Gutter Policy**: `gutter-compact` (8px) within dense parameter inspectors; standard `gutter` (16px) across primary functional panes.
- **Breakpoints**:
  - `Mobile` (< 768px): Stacked single-pane layout with bottom-sheet toggles for PDF viewing and chat.
  - `Tablet` (768px - 1024px): 50/50 collapsible split layout.
  - `Desktop / Workstation` (> 1024px): Multi-pane continuous workbench (Equipment Tree: 20%, Document Viewer: 45%, Q&A Analysis Console: 35%).

## Elevation & Depth

Visual hierarchy relies on **Tonal Layers** and **Low-Contrast Outlines** rather than dramatic drop shadows. In industrial and high-vibration environments, cast shadows introduce visual noise and reduce diagram clarity.

### Depth Rules
- **Layer 0 (Canvas Base)**: `#f8fafc` (Light) / `#0f172a` (Dark).
- **Layer 1 (Panels & Toolbars)**: `#ffffff` (Light) / `#1e293b` (Dark). Defined by a solid 1px border (`#e2e8f0` Light / `#334155` Dark).
- **Layer 2 (Floating Popovers, Coordinate Callouts & Context Modals)**: Base panel fill with a 1px border and a crisp, restrained drop shadow: `0 2px 4px -1px rgba(15, 23, 42, 0.08), 0 4px 6px -2px rgba(15, 23, 42, 0.05)`.
- **Bounding Boxes & Highlights**: 1.5px solid border using `#0284c7` with an internal fill of `rgba(2, 132, 199, 0.12)`.

## Shapes

This design system uses a **Soft (Level 1)** corner architecture (`0.25rem` / `4px`). This reinforces an engineered, machined finish:
- Base inputs, buttons, chips, and data cells use `4px` corner radii.
- Secondary container modules, such as document preview frames and chat bubbles, scale up to `rounded-lg` (`8px`).
- Circular geometry is strictly prohibited except for 6px status indicator pips.

## Components

### Buttons
- **Primary**: Solid Cobalt (`#0369a1`) background, `#ffffff` text, 4px corner radius, `space-sm` vertical by `space-md` horizontal padding. Hover shifts to `#0284c7`. Active state indents 1px down.
- **Secondary / Utility**: Transparent background, 1px solid border (`#cbd5e1` Light / `#475569` Dark), `#1e293b` (Light) / `#f8fafc` (Dark) text. Hover: `#f1f5f9` (Light) / `#334155` (Dark).
- **Destructive**: Outline or fill using Technical Crimson (`#dc2626`).

### Chips & Badges
- Strict monospaced text rendering (`code-sm` / `label-sm`).
- Height locked to 22px.
- **Verified Chip**: `#16a34a` border and text with `rgba(22, 163, 74, 0.08)` surface.
- **Pending Chip**: `#d97706` border and text with `rgba(217, 119, 6, 0.08)` surface.
- **Disabled / Staged**: `#64748b` border and text with neutral fill.

### Citation Pins & Source Tags
- Interactive chips embedded directly inside assistant answers (e.g., `[P. 44 §2.1]`).
- Styled with `JetBrains Mono`, solid 1px border (`#0284c7`), and light steel tint. Hover immediately shifts viewer focus and scrolls the PDF to the respective bounding box.

### Lists & Telemetry Tables
- Striped, border-bottom rows using `#e2e8f0` (Light) and `#334155` (Dark).
- Row height fixed at 32px for compact inspection mode.
- Numeric alignment: Right-aligned, monospace figures.

### Form Inputs & Query Bars
- Height: 36px for dense layouts; 44px for the main diagnostic query prompt.
- Inactive: 1px border (`#cbd5e1` Light / `#475569` Dark).
- Focus: 1.5px solid `#0369a1` with zero blurred halo ring—relying entirely on sharp border contrast.

### Cards & Viewer Viewports
- Flat, 1px perimeter border. Zero default ambient shadow.
- Header bars within cards are visually separated by a 1px bottom border and filled with an alternate tonal tint (`#f1f5f9` Light / `#1e293b` Dark) to anchor pane titles.