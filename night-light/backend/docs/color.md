# 🎨 Fotress SNSF — Complete Design System Reference

> **Source of truth:** [`src/index.css`](file:///c:/Fotress_Backup/src/index.css)
> All tokens below are CSS custom properties declared on `:root`.

---

## 1. Color Palette

### 1.1 Backgrounds

| Token | Light Mode | Dark Mode | Usage |
|---|---|---|---|
| `--bg-void` | `#f8fafc` | `#04080B` | Page / viewport fill |
| `--bg-deep` | `#f1f5f9` | `#060814` | Sunken areas, scrollbar track |
| `--bg-base` | `#f8fafc` | `#060814` | Body background |
| `--bg-surface` | `#ffffff` | `#0A112B` | Cards, inputs, avatars |
| `--bg-elevated` | `#f1f5f9` | `#0F1A2E` | Raised areas, toggles |
| `--bg-panel` | `#ffffff` | `#0A112B` | Sidebar, topbar, bottom bar |
| `--bg-card` | `#ffffff` | `#0F1A2E` | Stat cards, panel cards |
| `--bg-raised` | — | `#0F1A2E` | Dark-only raised layer |
| `--bg-overlay` | — | `#16223A` | Dark-only overlay layer |
| `--bg-sunken` | — | `#04080B` | Dark-only deepest layer |
| `--bg-hover` | `#f1f5f9` | `#16223A` | Hover state on items |
| `--bg-active` | `#e2e8f0` | `#2E3979` | Active / pressed state |
| `--bg-glass` | `rgba(255,255,255,0.92)` | `rgba(10,17,43,0.92)` | Glassmorphism panels |

### 1.2 Borders

| Token | Light Mode | Dark Mode | Usage |
|---|---|---|---|
| `--border-dim` | `#e2e8f0` | `#1a2d45` | Subtle dividers |
| `--border-mid` | `#cbd5e1` | `#1e3554` | Default borders |
| `--border-glow` | `#94a3b8` | `#2a4a6a` | Hover-state borders |
| `--border-accent` | `#3b82f6` | `#1e4a7a` | Focus ring, accent borders |

### 1.3 Text Colors

| Token | Light Mode | Dark Mode | Usage |
|---|---|---|---|
| `--text-primary` | `#0f172a` | `#EEEEF5` | Headings, primary content |
| `--text-secondary` | `#334155` | `#A6B0D0` | Body text, descriptions |
| `--text-tertiary` | — | `#8492D3` | Dark-only tertiary |
| `--text-muted` | `#64748b` | `#8492D3` | Labels, captions, meta |
| `--text-disabled` | — | `#2E3979` | Dark-only disabled text |
| `--text-dim` | `#94a3b8` | `#2E3979` | Timestamps, separators |

### 1.4 Accent / Semantic Colors

| Token | Light Mode | Dark Mode | Role |
|---|---|---|---|
| `--amber` | `#d97706` | `#f59e0b` | ⚡ Brand accent, logo, highlights |
| `--amber-dim` | `#b45309` | `#92610a` | Muted amber |
| `--amber-glow` | `rgba(217,119,6,0.12)` | `rgba(245,158,11,0.12)` | Amber badge/glow background |
| `--blue-electric` | `#2563eb` | `#3b82f6` | 🔵 Primary action, links, CTA |
| `--blue-glow` | `rgba(37,99,235,0.12)` | `rgba(59,130,246,0.12)` | Blue badge/glow background |
| `--cyan` | `#0891b2` | `#06b6d4` | 🔷 Data visualization, progress |
| `--cyan-glow` | `rgba(8,145,178,0.12)` | `rgba(6,182,212,0.12)` | Cyan badge background |
| `--green-ok` | `#059669` | `#10b981` | ✅ Success, online, healthy |
| `--green-glow` | `rgba(5,150,105,0.12)` | `rgba(16,185,129,0.12)` | Green badge background |
| `--red-alert` | `#dc2626` | `#ef4444` | 🔴 Error, danger, alerts |
| `--red-glow` | `rgba(220,38,38,0.12)` | `rgba(239,68,68,0.12)` | Red badge background |
| `--purple` | `#7c3aed` | `#8b5cf6` | 🟣 Secondary accent |
| `--orange` | `#ea580c` | `#f97316` | 🟠 Warning, secondary |

### 1.5 Badge Color System

Each semantic color has a badge combo: `background (glow) + text (base) + border (30% opacity)`

```css
.badge-amber  → bg: var(--amber-glow)   | color: var(--amber)        | border: rgba(217,119,6,0.3)
.badge-blue   → bg: var(--blue-glow)    | color: var(--blue-electric) | border: rgba(37,99,235,0.3)
.badge-green  → bg: var(--green-glow)   | color: var(--green-ok)     | border: rgba(5,150,105,0.3)
.badge-red    → bg: var(--red-glow)     | color: var(--red-alert)    | border: rgba(220,38,38,0.3)
.badge-cyan   → bg: var(--cyan-glow)    | color: var(--cyan)         | border: rgba(8,145,178,0.3)
```

---

## 2. Typography

### 2.1 Font Families

| Token | Stack | Usage |
|---|---|---|
| `--font-ui` | `'Inter', system-ui, -apple-system, sans-serif` | Body text, inputs, nav labels |
| `--font-display` | `'Inter', system-ui, sans-serif` | Headings, titles, bold labels |
| `--font-mono` | `'JetBrains Mono', 'Courier New', monospace` | Badges, timestamps, code, status |

### 2.2 Font Size Scale

| Size | Where Used |
|---|---|
| **22px** | Stat card values (`.md-stat-value`) |
| **18px** | Page titles, stat values, logo icons |
| **16px** | Clock time, hero titles, page title |
| **15px** | Page name (topbar), overview name, logo name, brand name |
| **14px** | Headline text, chat prompt symbol, nav icons |
| **13px** | **Base body size**, input text, nav labels, bubble content |
| **12px** | Body text, feature text, source labels, descriptions, buttons |
| **11px** | Nav item text, module names, pills, toolbar buttons, chat titles |
| **10px** | Status text, toolbar controls, mode buttons, bar labels |
| **9px** | **Mono labels** — section headers, timestamps, meta, badges, source tags |
| **8px** | **Micro mono** — sub-labels, brand tags, section dividers |

### 2.3 Font Weights

| Weight | Role |
|---|---|
| `900` | Hero logo name, page titles |
| `800` | Display headings, stat values, mono labels, badge text |
| `700` | Subheadings, clock, button labels, bold mono |
| `600` | Active items, nav selected, input labels, body emphasis |
| `500` | Default body weight, descriptions, regular text |

### 2.4 Letter Spacing Scale

| Spacing | Usage |
|---|---|
| `0.18em` | Brand sub-labels, layer headers |
| `0.16em` | Section headers, nav section labels |
| `0.14em` | Input labels, login label |
| `0.12em` | Panel titles, table headers, badge text |
| `0.10em` | Module numbers, time buttons, stat labels |
| `0.08em` | Clock display, logo name, page titles |
| `0.06em` | Logo name, tab labels |
| `0.05em` | Module icon, chat titles |
| `0.04em` | Page names, overview names |
| `0.02em` | Stat values |

### 2.5 Line Heights

| Value | Usage |
|---|---|
| `1.0` | Single-line values (stats, clock, logo) |
| `1.2` | Compact headings, module names |
| `1.35` | Headlines, cards |
| `1.4` | Feature text, message body |
| `1.45` | Chat bubbles |
| `1.5` | **Default body** (set on `<body>`) |
| `1.55` | History notes |
| `1.6` | Chat panel content |

---

## 3. Spacing System

### 3.1 Padding Scale

| Value | Where Used |
|---|---|
| `2px` | Micro: pill modifier, toggle padding |
| `3px` | Badge padding (vertical), tag padding |
| `4px` | Small button padding, ticker item padding, mode switch inner |
| `5px` | Feature item, toggle pill, time button, source item |
| `6px` | Resize handles, field row padding, label margins |
| `7px` | Feature chip, source item, chat list item |
| `8px` | Nav section padding, toolbar row, input padding |
| `9px` | Nav item padding, alert items, chat bubble, stat card, form inputs |
| `10px` | Topbar status, layer header, scroll padding, chat drawer header |
| `11px` | Login submit button |
| `12px` | Sidebar header, chat area, card padding, input wrapper, pill bar |
| `14px` | Chat messages, topbar area, panel labels, sidebar items |
| `16px` | Chat panel padding, bubble content inner, module card, panel cards |
| `18px` | Panel margins, user management |
| `20px` | Dashboard area, topbar horizontal, map controls offset |
| `24px` | Login page main, user management page, chat launcher offset |
| `28px` | Empty state, user management page horizontal |
| `32px` | Login card padding |

### 3.2 Gap Scale (Flexbox / Grid)

| Value | Where Used |
|---|---|
| `1px` | News items, alert list |
| `2px` | Logo text, nav items, button text |
| `3px` | Stat cards, metric labels |
| `4px` | Header actions, history toggle, typing dots, bubble meta |
| `5px` | Bar chart rows, history items |
| `6px` | Stats grid, toolbar actions, time buttons, module tiles |
| `7px` | Feature chip, source items |
| `8px` | Chat messages, toolbar, source list items, form fields |
| `10px` | Sidebar icon/text, overview cards, topbar elements |
| `12px` | Chat messages list, form gaps, body grid |
| `14px` | Dashboard grid, body grid, overview row |
| `16px` | Overview card inner, dashboard messages |
| `18px` | Topbar elements, common strip items |

### 3.3 Margin Scale

| Value | Where Used |
|---|---|
| `1px` | Logo text spacing |
| `2px` | Clock date, module label |
| `3px` | Alert meta, metric label |
| `4px` | Expanded meta, hero sub, submit button margin-top |
| `6px` | Headline margin, layer header label, form labels |
| `8px` | Layer header gap, card header margin |
| `10px` | Home button margin, resend margin, chat list padding |
| `12px` | Card footer, metrics row margin |
| `14px` | User panel title margin |
| `16px` | Input bottom margin, error margin, password wrap |
| `18px` | Login foot margin |
| `20px` | Header margin, panel margin |
| `28px` | Login brand margin |

---

## 4. Layout Dimensions

### 4.1 Fixed Layout Tokens

| Token | Value | Component |
|---|---|---|
| `--topbar-h` | `56px` | TopBar height |
| `--leftmenu-w` | `220px` | Left sidebar width |
| `--rightmenu-w` | `200px` | Right sidebar width |
| `--bottom-h` | `180px` | Bottom panel height |

### 4.2 Collapsed States

| Component | Collapsed Size |
|---|---|
| Left sidebar | `52px` |
| Floating chat (minimized) | `48px` height |
| Chat launcher bubble | `56px × 56px` |

### 4.3 Component Dimensions

| Component | Size |
|---|---|
| Logo mark | `34px × 34px` |
| Sidebar module icon | `36px × 36px` |
| Chat avatar (panel) | `32px × 32px` |
| Chat avatar (floating) | `26px × 26px` |
| User avatar (topbar) | `22px × 22px` |
| Collapse button | `24px × 24px` |
| Floating chat box | `380px × 480px` |
| Live ticker | `36px` height |
| Common strip | `68px` height |
| Chat header | `48px–52px` height |
| Login card | `max-width: 380px` |
| Active bar | `3px × 18px` |
| Severity bar | `3px` width |
| Scrollbar | `5px × 5px` |
| Pulse dot | `7px × 7px` |
| Layer toggle | `28px × 15px` |
| Toggle knob | `9px × 9px` |
| Active dot | `5px × 5px` |
| Location layer dot | `6px × 6px` |

---

## 5. Border Radius

| Value | Usage |
|---|---|
| `2px` | Scrollbar, active bar, inner bar fills, progress bar |
| `3px` | Badge, source tags, ticker tags, micro elements |
| `4px` | Panel cards (compact), stat cards, buttons, nav tags |
| `5px` | Small buttons, source items |
| `6px` | Logo mark, sidebar icon, card containers, inputs, buttons |
| `8px` | Module dashboard cards, layer panels, stat cards, glass panels |
| `10px` | Login card, user management panel, floating chat border |
| `12px` | Country hover card, chat bubbles, mode switch, toolbar buttons |
| `16px` | Location pills |
| `20px` | Theme toggle, user chip |
| `30px` | Location pill bar |
| `50%` | Circles: avatars, dots, pulse, launcher |

---

## 6. Shadows

| Token | Light Mode | Dark Mode | Usage |
|---|---|---|---|
| `--card-shadow` | `0 2px 10px rgba(15,23,42,0.04), 0 1px 3px rgba(15,23,42,0.06)` | `0 4px 14px rgba(0,0,0,0.4)` | Cards, buttons, inputs |
| `--panel-shadow` | `0 10px 25px rgba(15,23,42,0.07)` | `0 10px 30px rgba(0,0,0,0.5)` | Panels, overlays, glass panels |
| `--glow-shadow` | `0 0 20px rgba(37,99,235,0.1)` | `0 0 20px rgba(59,130,246,0.2)` | Focus / accent glow |

### Inline Shadows

| Shadow | Usage |
|---|---|
| `0 8px 24px rgba(0,0,0,0.22), 0 0 24px rgba(37,99,235,0.35)` | Chat launcher bubble |
| `0 12px 30px rgba(0,0,0,0.28), 0 0 34px rgba(37,99,235,0.5)` | Launcher hover |
| `-20px 0 45px rgba(0,0,0,0.25), 0 0 30px rgba(37,99,235,0.14)` | Chat drawer |
| `0 12px 32px rgba(0,0,0,0.25)` | Country hover card |

---

## 7. Transitions & Animations

### 7.1 Timing Tokens

| Token | Value | Usage |
|---|---|---|
| `--fast` | `150ms` | Hover states, quick interactions |
| `--mid` | `280ms` | Theme transitions, sidebar collapse |
| `--ease` | `cubic-bezier(0.16, 1, 0.3, 1)` | Smooth spring-like easing |

### 7.2 Keyframe Animations

| Name | Duration | Description |
|---|---|---|
| `pulse` | `2s` infinite | Dot scale 1→0.7→1 + opacity |
| `fadeIn` | `0.2s` | Y+6px → 0 + opacity |
| `fadeInFast` | `0.15s` | Y+4px → 0 + opacity |
| `slideRight` | `var(--mid)` | X-12px → 0 + opacity |
| `slideInDrawer` | `0.28s` | Opacity 0→1 |
| `ticker` | `40s` linear infinite | Horizontal scroll marquee |
| `float` | `3s` infinite | Y±6px hover effect |
| `typingBounce` | `1s` infinite | Y-4px bounce with cyan glow |
| `pulseGlow` | `1.8s` infinite | Chat launcher pulse dot |

---

## 8. Glassmorphism & Effects

| Property | Value |
|---|---|
| Background | `var(--bg-glass)` — 92% opacity white/dark |
| Backdrop filter | `blur(12px)` – `blur(20px)` |
| Border | `1px solid var(--border-mid)` |
| Glow gradient (topbar) | `linear-gradient(90deg, transparent, rgba(37,99,235,0.4/0.5), rgba(217,119,6,0.3), transparent)` |
| Progress gradient | `linear-gradient(90deg, var(--blue-electric), var(--cyan))` |
| Text glow (logo) | `filter: drop-shadow(0 0 4px/6px var(--amber))` |

---

## 9. Z-Index Layers

| Z-Index | Component |
|---|---|
| `9999` | Floating chat drawer |
| `9998` | Chat launcher bubble / minimized bubble |
| `100` | Topbar, floating chat card |
| `30` | Map controls |
| `25` | Top news card |
| `20` | Topbar (home), location pills |
| `10` | Layer panel, time controls, stats bar, module launcher |
| `3` | Chat drawer header (above resize handles) |
| `2` | Resize handles |

---

## 10. Grid & Layout Patterns

### 10.1 Grid Templates

| Pattern | Columns | Usage |
|---|---|---|
| Dashboard body | `240px 1fr 240px` | 3-column with fluid center |
| Compact body | `220px 1fr 220px` | Module CSS-module variant |
| Stats grid | `repeat(4, 1fr)` | 4-column equal stat cards |
| Metrics row | `repeat(3, 1fr)` | 3-column metric display |
| Features grid | `repeat(auto-fill, minmax(200px, 1fr))` | Responsive feature chips |

### 10.2 Flexbox Patterns

| Pattern | Usage |
|---|---|
| `row + gap: 18px` | TopBar, common strip |
| `row + gap: 10px` | Logo, sidebar header, overview |
| `row + gap: 8px` | Status rows, meta displays |
| `row + gap: 6px` | Button groups, pill items |
| `row + gap: 4px` | Compact button groups, typing dots |
| `column + gap: 16px` | Dashboard content sections |
| `column + gap: 12px` | Panel card content |
| `column + gap: 8px` | Source lists, bar charts |
| `column + gap: 2px` | Nav items |

---

## 11. Interactive States

### 11.1 Hover Effects

| Element | Effect |
|---|---|
| Cards | `translateY(-2px)` + border glow |
| Buttons | `translateY(-1px)` + `brightness(1.1)` |
| Module tiles | `translateX(-4px)` + panel shadow |
| Pills | `translateY(-1px)` + blue border |
| Launcher | `translateY(-2px) scale(1.05)` + enhanced shadow |

### 11.2 Focus States

| Element | Effect |
|---|---|
| Inputs | `border: var(--border-accent)` + `box-shadow: 0 0 0 3px var(--blue-glow)` |
| Chat input | `border: var(--blue-electric)` + `box-shadow: 0 0 0 3px rgba(37,99,235,0.15)` |

### 11.3 Active States

| Element | Visual |
|---|---|
| Nav item | `bg: var(--bg-hover)` + `font-weight: 600` + `3px` accent bar |
| Tab | `color: var(--text-primary)` + `2px` bottom border |
| Time button | `bg: var(--blue-glow)` + blue border + blue text |
| Mode button | `bg: var(--blue-electric)` + white text |
| Module button | `bg: var(--bg-hover)` + `font-weight: 600` |
| News item | `bg: var(--bg-hover)` + `3px` amber left border |

---

## 12. Quick-Reference: Token Map for Developers

```
BACKGROUNDS       BORDERS           TEXT               ACCENTS
──────────        ────────          ──────             ────────
--bg-void         --border-dim      --text-primary     --amber / --amber-glow
--bg-deep         --border-mid      --text-secondary   --blue-electric / --blue-glow
--bg-base         --border-glow     --text-muted       --cyan / --cyan-glow
--bg-surface      --border-accent   --text-dim         --green-ok / --green-glow
--bg-elevated                                          --red-alert / --red-glow
--bg-panel        FONTS             LAYOUT             --purple
--bg-card         ──────            ──────             --orange
--bg-hover        --font-ui         --topbar-h (56px)
--bg-active       --font-display    --leftmenu-w (220px)
--bg-glass        --font-mono       --rightmenu-w (200px)
                                    --bottom-h (180px)
SHADOWS           TIMING
──────            ──────
--card-shadow     --fast (150ms)
--panel-shadow    --mid (280ms)
--glow-shadow     --ease (cubic-bezier)
```

---

> [!TIP]
> Always use CSS custom properties (`var(--token)`) instead of hardcoded hex values. This ensures both light and dark themes stay consistent across all modules.
