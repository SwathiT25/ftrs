# OSINT ADSB Flight Tracking Platform
## Comprehensive User Guide: Rule Builder & Watchlist (User Preferences)

---

## Table of Contents
1. [Introduction & Overview](#1-introduction--overview)
2. [Section 1: Rule Builder & Anomaly Engine](#2-section-1-rule-builder--anomaly-engine)
   - [2.1 Core Concepts & Real-Time Evaluation](#21-core-concepts--real-time-evaluation)
   - [2.2 Navigating to the Rule Builder](#22-navigating-to-the-rule-builder)
   - [2.3 Rule Builder Dashboard & KPI Overview](#23-rule-builder-dashboard--kpi-overview)
   - [2.4 Managing Core System Rules](#24-managing-core-system-rules)
   - [2.5 Operational Thresholds & Customizable Parameters](#25-operational-thresholds--customizable-parameters)
   - [2.6 Core Rules Reference Catalog](#26-core-rules-reference-catalog)
   - [2.7 Creating & Managing Custom User-Defined Rules](#27-creating--managing-custom-user-defined-rules)
   - [2.8 Multi-Channel Notification Configuration](#28-multi-channel-notification-configuration)
3. [Section 2: User Preferences Window — Flights of Interest (Watchlist)](#3-section-2-user-preferences-window--flights-of-interest-watchlist)
   - [3.1 Strategic Purpose of the Global Watchlist](#31-strategic-purpose-of-the-global-watchlist)
   - [3.2 Dashboard Star Button Integration & Fast Watchlist Toggle](#32-dashboard-star-button-integration--fast-watchlist-toggle)
   - [3.3 Tactical Map "Watchlist Only" Mode](#33-tactical-map-watchlist-only-mode)
   - [3.4 Accessing the User Preferences Window](#34-accessing-the-user-preferences-window)
   - [3.5 Adding Aircraft of Interest to the Watchlist](#35-adding-aircraft-of-interest-to-the-watchlist)
   - [3.6 Summary KPI Cards & Analytics](#36-summary-kpi-cards--analytics)
   - [3.7 Searching, Filtering, and Managing Tracked Flights](#37-searching-filtering-and-managing-tracked-flights)
   - [3.8 Anomaly Priority Elevation for Watchlist Aircraft](#38-anomaly-priority-elevation-for-watchlist-aircraft)
4. [Section 3: Aircraft Verification & Master Registry Self-Refinement](#4-section-3-aircraft-verification--master-registry-self-refinement)
   - [4.1 Purpose & Self-Refinement Architecture](#41-purpose--self-refinement-architecture)
   - [4.2 Dual Verification Touchpoints](#42-dual-verification-touchpoints)
5. [Best Practices & Operational Recommendations](#5-best-practices--operational-recommendations)
6. [Known Issues (2026-10-03)](#6-known-issues-2026-10-03)

---

## 1. Introduction & Overview

The **OSINT ADSB Flight Tracking Platform** provides real-time military and geopolitical airspace surveillance by combining multi-source ADS-B streaming telemetry, FlightRadar24 data clouds, OpenSky networks, and an internal 520,000+ aircraft master registry.

This user guide provides step-by-step documentation for two essential operational modules:
1. **Rule Builder & Anomaly Engine**: Configure dynamic boundary rules, kinematic thresholds, emergency transponder responses, and build custom zero-code anomaly rules.
2. **User Preferences Window (Flights of Interest / Watchlist)**: Pinpoint high-priority aircraft (by ICAO HEX or Callsign), monitor their live telemetry in a centralized dashboard, toggle watchlist mode on the live map, and automatically elevate triggered anomalies.

---

## 2. Section 1: Rule Builder & Anomaly Engine

### 2.1 Core Concepts & Real-Time Evaluation
Every live aircraft received from streaming feeds is evaluated in sub-seconds against active anomaly rules. When a flight breaches an operational metric or matches a rule condition:
- An **Anomaly Record** is created in the database.
- The flight marker on the Tactical Map shifts color (e.g., Pulsing Red for Critical Anomaly).
- Real-time **In-App Notifications** pop up for operators.
- **SMTP Email Dispatches** are sent to registered operations centers if configured.

### 2.2 Navigating to the Rule Builder
- In the left sidebar navigation, click the **Rule Builder** icon (Pencil / Rule Icon) — shown to **admins only** — or navigate to:
  ```
  http://<HOST>:8301/adsb-data/rule-builder        (production; :3000 with the Vite dev server)
  ```

```
┌────────────────────────────────────────────────────────────────────────┐
│                        SIDEBAR NAVIGATION                              │
├────────────────────────────────────────────────────────────────────────┤
│  [⊞] Tactical Dashboard (Live Map)                                     │
│  [💬] AI Airspace Chat Assistant                                       │
│  [📊] Tactical Statistics & Analytics                                  │
│  [✎] RULE BUILDER & ANOMALY ENGINE  <── CLICK HERE                     │
│  [⭐] USER PREFERENCES (WATCHLIST)                                      │
│  [⚙] System Admin Settings                                            │
└────────────────────────────────────────────────────────────────────────┘
```

### 2.3 Rule Builder Dashboard & KPI Overview
The top of the Rule Builder screen presents 4 key metric cards:
- **Total System Rules**: Total count of loaded rules (`Core Rules + Custom Rules`).
- **Active Engine Rules**: Number of rules currently evaluated in real-time.
- **Email Alert Toggles**: Count of rules configured to dispatch immediate SMTP emails.
- **In-App Notifications**: Count of rules feeding live UI popup notifications.

Below the KPI cards, use the **Search Bar**, **Category Filter**, and **Severity Filter** (`All`, `Critical`, `High`, `Medium`, `Low`) to quickly locate specific rules.

---

### 2.4 Managing Core System Rules

The **Core System Rules** tab displays all baseline military and geopolitical surveillance rules.

Each rule card provides:
1. **Rule Identification Header**: Shows the unique Rule Code (e.g., `MIL-001`, `RULE-001`), Rule Title, Category Badge, and Severity Level dropdown.
2. **Rule Description & Logic Link**: Click `"Read Rule Logic & Example"` to expand detailed operational rationales, real-world scenario examples, and trigger conditions.
3. **Multi-Channel Toggles**:
   - **Rule Status**: Toggle rule `Active` or `Inactive`.
   - **Send Email Alert**: Enable/disable automated email notifications for this rule.
   - **In-App Alert**: Enable/disable live badge notifications and sirens in the browser.
4. **Action Buttons**:
   - **Save Rule**: Persists that rule's modifications to the live engine. **Caution:** saving one rule reloads every rule from the server, discarding unsaved edits on any *other* rule card — save each rule before editing the next (see Known issues).
   - **Reset Default**: Restores system factory parameters for that rule.

---

### 2.5 Operational Thresholds & Customizable Parameters

Core rules allow operators to customize numerical and geographical operational bounds:

| Parameter Key | Parameter Label | Units / Type | Example / Permitted Range | Description |
| :--- | :--- | :--- | :--- | :--- |
| `max_altitude_ft` | Maximum Altitude Ceiling | Feet (`ft`) | `500` to `60,000 ft` (e.g. `8,000`) | Upper altitude limit for low-altitude penetration or loitering detection. |
| `max_speed_kts` | Maximum Speed Threshold | Knots (`kts`) | `30` to `1,500 kts` (e.g. `180`) | Speed ceiling for low-speed surveillance or drone classification. |
| `duration_mins` | Circling Duration Limit | Minutes (`mins`) | `5` to `300 mins` (e.g. `55`) | Minimum flight duration within an orbit before triggering loiter alarms. |
| `circular_variance_R` | Circular Fit Variance ($R$) | Ratio | `0.10` to `1.00` (e.g. `0.80`) | Geometric radius consistency ratio used to confirm circular ISR patterns. |
| `border_proximity_km` | Border Proximity Alert Buffer | Kilometers (`km`) | `5` to `300 km` (e.g. `50`) | Buffer distance from international borders to trigger tactical alerts. |
| `min_alt_baro_ft` | Min Barometric Altitude | Feet (`ft`) | `0` to `50,000 ft` (e.g. `1,000`) | Minimum altitude threshold for sensor validation. |
| `max_mismatch_ft` | Max Altitude Discrepancy | Feet (`ft`) | `500` to `20,000 ft` (e.g. `4,000`) | Discrepancy threshold between barometric and geometric altitude before flagging spoofing. |
| `gap_minutes` | Telemetry Signal Loss Gap | Minutes (`mins`) | `2` to `120 mins` (e.g. `15`) | Time without transponder signal near sensitive borders before flagging a dark flight. |
| `rapid_delta_ft` | Rapid Altitude Delta | Feet (`ft`) | `500` to `15,000 ft` (e.g. `3,000`) | Altitude change within a short time window signaling steep dive or climb. |
| `squawks` | Emergency Transponder Codes | Octal Squawk Codes | `7700`, `7500`, `7600`, `7400` | Transponder emergency codes monitored in real-time. |
| `monitored_countries` | Monitored Country List | Country Names | Pakistan, China, Nepal, Iran, etc. | Geographical boundary airspaces tracked for border crossing rules. |

---

### 2.6 Core Rules Reference Catalog

*(Note: Experimental Airport and Geofence rules under development are omitted from this production catalog).*

```
┌───────────┬─────────────────────────────────────────────────┬──────────────────┬──────────────┐
│ Rule Code │ Rule Name                                       │ Category         │ Default Sev. │
├───────────┼─────────────────────────────────────────────────┼──────────────────┼──────────────┤
│ MIL-001   │ Foreign Military Enters Monitored Airspace      │ Military Border  │ CRITICAL     │
│ MIL-002   │ Cross-Border Military Airspace Movement         │ Military Border  │ CRITICAL     │
│ MIL-003   │ Domestic Military Flight in Home Airspace       │ Military Patrol  │ MEDIUM       │
│ RULE-001  │ Emergency Transponder Squawk Detected           │ Transponder/IFF  │ CRITICAL     │
│ RULE-002  │ High-Altitude Strategic Incursion               │ Tactical Airspace│ HIGH         │
│ RULE-003  │ High-Speed Low-Altitude Penetration Flight      │ Kinematics       │ CRITICAL     │
│ RULE-004  │ IFF Transponder Dark Flight / Sudden Signal Loss│ Transponder/IFF  │ HIGH         │
│ RULE-005  │ Restricted Airspace & Border Buffer Breach      │ Geopolitical     │ CRITICAL     │
│ RULE-006  │ Livery / Callsign Deceptive Mismatch            │ Deception/Spoof  │ HIGH         │
│ RULE-007  │ Circular / Loitering ISR Orbit Detection        │ Reconnaissance   │ HIGH         │
│ RULE-008  │ Extreme Rate of Climb / Intercept Maneuver      │ Kinematics       │ HIGH         │
│ RULE-009  │ Signal Dropout Near Frontier Perimeter          │ Border Security  │ HIGH         │
│ RULE-010  │ Multi-Incursion Repetitive Border Probing       │ Tactical Border  │ CRITICAL     │
│ RULE-011  │ Border Proximity Buffer Surge                   │ Early Warning    │ HIGH         │
│ RULE-012  │ Kinematic Envelope Exceedance (Mach / G-Force)  │ Flight Dynamics  │ MEDIUM       │
│ RULE-013  │ Discrepant Origin / Flight Path Deviation       │ Route Anomaly    │ MEDIUM       │
└───────────┴─────────────────────────────────────────────────┴──────────────────┴──────────────┘
```

#### Detailed Rule Profiles:
- **`MIL-001` (Foreign Military Enters Monitored Airspace)**:
  - *Trigger*: An aircraft verified as `Military` crosses the geographical polygon of a monitored nation (e.g., Pakistan, China, Iran, Myanmar).
  - *Severity*: CRITICAL when both type and country are verified; MEDIUM if identity is unconfirmed.
- **`RULE-001` (Emergency Transponder Squawk)**:
  - *Trigger*: Transponder broadcasts `7700` (General Emergency), `7500` (Hijacking / Unlawful Interference), `7600` (Radio Loss), or `7400` (UAV Lost Link).
  - *Severity*: CRITICAL for 7700/7500; HIGH for 7600/7400.
- **`RULE-004` (IFF Transponder Dark Flight / Sudden Signal Loss)**:
  - *Trigger*: Aircraft operating within a configurable distance of sensitive sectors suddenly ceases ADS-B transponder broadcast for longer than `gap_minutes`.
  - *Severity*: HIGH.
- **`RULE-007` (Circular / Loitering ISR Orbit)**:
  - *Trigger*: Aircraft flies in repetitive loops (evaluated by variance $R \ge 0.80$) for more than `duration_mins` at altitude $\le$ `max_altitude_ft`, indicating reconnaissance/surveillance.
  - *Severity*: HIGH.

---

### 2.7 Creating & Managing Custom User-Defined Rules

The Rule Builder includes a **Zero-Code Custom Rule Engine** allowing operators to define tactical anomaly detection rules without writing code.

#### Step 1: Open Custom Rules Tab & Modal
1. Click the **Custom User-Defined Rules** tab at the top of the Rule Builder.
2. Click the **`+ Create New Custom Rule`** button.

#### Step 2: Define Rule Metadata
- **Rule Name**: Descriptive operational title (e.g., *"Low Altitude High Speed Patrol - Sector B"*).
- **Category**: Functional tag (e.g., *Military Surveillance*, *Custom Border Watch*, *VIP Security*).
- **Severity Level**: Select `Critical`, `High`, `Medium`, or `Low`.
- **Logic Operator**: Choose `AND` (all conditions must match) or `OR` (any condition matches).

#### Step 3: Add Conditions
Click **`+ Add Condition`** to add multi-parameter filters.

**Available Fields & Condition Operators**:
```
┌─────────────────────────────────┬────────────────────────────────────────────────────────┐
│ Field Name                      │ Supported Comparison Operators                         │
├─────────────────────────────────┼────────────────────────────────────────────────────────┤
│ Aircraft Callsign / Flight No.  │ Starts With, Ends With, Contains, Equals, In List      │
│ Barometric Altitude (ft)        │ >, <, >=, <=, Equals, Not Equals                       │
│ Ground Speed (kts)              │ >, <, >=, <=, Equals, Not Equals                       │
│ Vertical Climb/Descent (ft/min) │ >, <, >=, <=                                           │
│ Transponder Squawk Code         │ Equals, In List (e.g., 7700, 7500), Starts With        │
│ Registration Country            │ Equals, In List, Contains Substring                    │
│ Operating Airline / Entity      │ Contains Substring, Equals                             │
│ Tail Number / Registration      │ Starts With, Contains, Equals                          │
│ Distance to Land Border (km)    │ <=, <, >=, >                                           │
│ Target Coordinate Proximity     │ Within Radius (km) of Latitude / Longitude             │
└─────────────────────────────────┴────────────────────────────────────────────────────────┘
```

#### Step 4: Configure Output Channels & Save
- Toggle **Enable Rule on Creation**, **Send Email Alerts**, and **Send In-App Notifications**.
- Click **Save Custom Rule**. The rule takes effect immediately across all active ADS-B data streams.

---

### 2.8 Multi-Channel Notification Configuration

Each rule (Core or Custom) can be configured with independent alert channels:
- **Rule Status Toggle**: Instantly pauses or resumes evaluation.
- **Send Email Alert Toggle**: Sends immediate SMTP dispatch to configured defense intelligence mailing lists when triggered.
- **In-App Alert Toggle**: Delivers live toast alerts and updates the top notification counter. (There is currently no audio; the notification drawer's "Mute Chime" option has no effect.)

---

## 3. Section 2: User Preferences Window — Flights of Interest (Watchlist)

### 3.1 Strategic Purpose of the Global Watchlist
The **User Preferences Window — Flights of Interest** serves as the operational focal point for high-value target (HVT) tracking. When an aircraft is added to the watchlist:
- It is pinned for continuous monitoring regardless of air traffic volume.
- Operators can filter the entire tactical map to show **only** watchlisted flights.
- Any anomaly triggered by a watched flight is automatically **elevated to CRITICAL priority**.

---

### 3.2 Dashboard Star Button Integration & Fast Watchlist Toggle

Operators can add flights to the global watchlist directly from the **Live Tactical Dashboard**:

```
┌──────────────────────────────────────────────────────────────────────────────┐
│  LIVE FLIGHT DETAILS PANEL                                           [✖]     │
├──────────────────────────────────────────────────────────────────────────────┤
│  CALLSIGN: PAF102            REGISTRATION: 16-102                            │
│  ICAO HEX: 7612AB            COUNTRY: Pakistan (predicted)                   │
│  TYPE: JF-17 Thunder         CATEGORY: Military (Fighter)                    │
│  ALTITUDE: 24,500 ft         SPEED: 480 kts        HEADING: 142°             │
├──────────────────────────────────────────────────────────────────────────────┤
│  [⭐ ADD TO WATCHLIST]  <── CLICK STAR BUTTON TO INSTANTLY PIN FLIGHT         │
└──────────────────────────────────────────────────────────────────────────────┘
```

1. Click on any aircraft marker on the Live Tactical Map to open the **Flight Details Panel**.
2. Click the **Star Icon (`⭐`) / "Add to Watchlist"** button in the header.
3. The star turns golden, and the flight is immediately synced to the global watchlist.
4. Clicking the star again on an active watchlist aircraft immediately removes it.

---

### 3.3 Tactical Map "Watchlist Only" Mode

On the Tactical Map (Dashboard), located in the top-left floating control bar:
- **`[• WATCHLIST ONLY]` Button**:
  - Click to activate **Watchlist Only Mode**.
  - The map dims out all standard air traffic and highlights **only** flights currently on your active watchlist.
  - The status button updates to **`[• WATCHLIST ACTIVE]`** with an active pulsing indicator.
  - Click again to return to full airspace view.

---

### 3.4 Accessing the User Preferences Window

To access the complete Watchlist management interface:
- Click the **User Preferences (Watchlist)** icon in the sidebar navigation, or navigate directly to:
  ```
  http://<HOST>:8301/adsb-data/user-preferences    (production; :3000 with the Vite dev server)
  ```

---

### 3.5 Adding Aircraft of Interest to the Watchlist

The left pane of the User Preferences Window provides the **Add Aircraft of Interest** module:

```
┌─────────────────────────────────────────────────────────┐
│  + Add Aircraft of Interest                             │
├─────────────────────────────────────────────────────────┤
│  SEARCH DB FIRST:                                       │
│  [ Enter HEX or Callsign...                ] [🔍 Search] │
├─────────────────────────────────────────────────────────┤
│  ICAO HEX ID                  Callsign                  │
│  [ e.g. 7612AB              ] [ e.g. PAF102           ] │
│                                                         │
│  Category                     Sub-Category              │
│  [ Military ▼               ] [ Fighter ▼             ] │
│                                                         │
│  Notes / Remarks:                                       │
│  [ Priority border patrol observation...              ] │
│                                                         │
│  [        Add to Global Watchlist                     ] │
└─────────────────────────────────────────────────────────┘
```

#### Method A: Auto-Lookup from Database
1. In the **SEARCH DB FIRST** box, type a known ICAO HEX code (e.g., `7612AB`) or Callsign (e.g., `PAF102`) and click the **Search (🔍)** button.
2. The platform queries the 520,000+ Master Aircraft Registry and live feeds, auto-populating Registration, Category, Sub-Category, and Country.
3. Add any relevant operational notes in the **Notes / Remarks** box.
4. Click **`Add to Global Watchlist`**.

#### Method B: Manual Definition
1. Enter the **ICAO HEX ID** (6-character hex code, e.g., `7612AB`).
2. Enter the **Callsign** (e.g., `PAF102`).
3. Select the **Category** (`Military`, `VIP`, `Commercial`, `UAV`, `Private`, `General Aviation`, `Cargo`, `Other`).
4. Select the **Sub-Category** (`Fighter`, `Bomber`, `Transport`, `Reconnaissance`, `Helicopter`, `UAV/Drone`, `Head of State`, `Passenger`, etc.).
5. Enter operational **Notes / Remarks**.
6. Click **`Add to Global Watchlist`**.

---

### 3.6 Summary KPI Cards & Analytics

The top of the User Preferences Window displays 4 live KPI summary cards:

1. **Total Flights of Interest**: Total number of aircraft registered on the global watchlist.
2. **Live Tracked Flights**: Number of watchlisted aircraft currently airborne and transmitting active telemetry on live radar feeds.
3. **Category Breakdown**: Distribution of watchlisted targets across categories (e.g., `Mil: 13`, `VIP: 4`, `Comm: 103`, `Others: 28`).
4. **Active Anomalies Count**: Total active anomalies triggered by watchlisted aircraft, automatically elevated to **CRITICAL**.

---

### 3.7 Searching, Filtering, and Managing Tracked Flights

#### Search & Multi-Filter Bar:
- **Search Watchlist**: Instant full-text search across Callsign, HEX code, Route, Country, and Notes.
- **Date Filter**: Filter flights by date added.
- **Category Dropdown**: Filter by `All Categories`, `Military`, `VIP`, `Commercial`, `UAV`, etc.
- **Status Dropdown**: Filter by `All Statuses`, `Live Tracked` (currently flying), or `Not Tracked as of now`.

#### Main Watchlist Table Structure:

```
┌─────────────┬──────────┬──────────────┬───────────────────┬──────────────┬─────────────┬───────────┬──────────────┬─────────┐
│ AIRCRAFT    │ CATEGORY │ STATUS       │ ROUTE             │ ALT & SPEED  │ BORDER/POS  │ ANOMALIES │ ADDED BY     │ ACTIONS │
├─────────────┼──────────┼──────────────┼───────────────────┼──────────────┼─────────────┼───────────┼──────────────┼─────────┤
│ PAF102      │ Military │ Live Tracked │ Lahore Sector     │ Alt: 24,500ft│ 18 km West  │     2     │ Admin        │ [Toggle]│
│ HEX: 7612AB │ Fighter  │ (Green)      │ ✈ Regional Patrol │ Spd: 480 kts │ Pakistan    │ (Critical)│ 09/29/2026   │ [Delete]│
├─────────────┼──────────┼──────────────┼───────────────────┼──────────────┼─────────────┼───────────┼──────────────┼─────────┤
│ VIP-01      │ VIP      │ Not Tracked  │ Beijing Capital   │ —            │ —           │     0     │ User/Intel   │ [Toggle]│
│ HEX: 780123 │ HeadSt.  │ (Gray)       │ ✈ Unknown         │ —            │ China       │           │ 09/28/2026   │ [Delete]│
└─────────────┴──────────┴──────────────┴───────────────────┴──────────────┴─────────────┴───────────┴──────────────┴─────────┘
```

#### Row Data & Actions:
- **Aircraft**: Displays Callsign, ICAO HEX code, and custom notes.
- **Category & Sub-Category**: Color-coded badges (Red for Military, Purple for VIP, Blue for Commercial).
- **Status**: Live green badge (`Live Tracked`) when transmitting live telemetry; gray badge (`Not tracked as of now`) when grounded or out of coverage.
- **Route**: Origin and destination airports or sector regions.
- **Altitude & Speed**: Live barometric altitude (`ft`) and ground speed (`kts`).
- **Border / POS**: Proximity distance to nearest international border and current airspace country.
- **Anomalies**: Number of active anomalies flagged on this flight.
- **Actions**:
  - **User Toggle Icon (`👤`)**: Toggle flight active tracking status on/off.
  - **Delete Icon (`🗑`)**: Permanently remove the aircraft from the global watchlist.

---

### 3.8 Anomaly Priority Elevation for Watchlist Aircraft

When an aircraft on the Watchlist triggers any baseline rule (such as loitering, speed deviation, or border proximity):
1. The anomaly engine automatically elevates its severity to **`CRITICAL`**.
2. The flight is prioritized at the top of the **Anomaly Alert Stream**.
3. Tactical alert dispatches and audio alarms are immediately initiated.

---

## 4. Section 3: Aircraft Verification & Master Registry Self-Refinement

### 4.1 Purpose & Self-Refinement Architecture
The **Master Aircraft Registry Self-Refinement** capability allows intelligence analysts and mission operators to audit, correct, and verify aircraft metadata (such as Registration Country, Aircraft Category, Subcategory, Model, and Operator).

When an operator edits or confirms an aircraft's metadata:
1. **Instant Tactical Sync**: The live tactical flights table is updated immediately on the live map and detail panel.
2. **Master Registry Persistence**: The record is saved to the central 520,000+ aircraft database (`classification_master_aircraft_registry`) with an `is_user_verified = TRUE` flag, timestamp, and analyst notes.
3. **Future-Proofing (100% Verified)**: Whenever this aircraft (identified by ICAO HEX) appears in future airspace streaming data, the classification engine assigns **Stage 1 (100% Confirmed)** confidence, suppressing heuristic `(predicted)` tags and displaying the official **`🛡️ Verified`** badge.

---

### 4.2 Dual Verification Touchpoints

Operators can verify or override aircraft metadata via two intuitive workflows:

#### Touchpoint A: 1-Click Verification from Live Flight Details Panel
1. Click on any aircraft marker on the **Tactical Map**.
2. In the Flight Details slide-over panel, open the **Overview Tab**.
3. Under the **Classification & Identity** section, observe the current verification status:
   - **`🛡️ Verified`** (Green Shield): Confirmed and verified by a user/analyst.
   - **`✓ Confirmed`** (Blue Check): Sourced from official database registry.
   - **`(predicted)`** (Yellow/Amber): Inferred heuristically by the classification engine from callsign/squawk.
4. Click the **`[✏️ Verify / Edit]`** button next to the Country or Category field.
5. In the **Verify Aircraft Identity** modal:
   - Verify or modify **Registration Country** (e.g., Change *Malaysia* to *Morocco*).
   - Verify or select **Aircraft Category** (`Military`, `VIP / Head of State`, `Commercial / Cargo`, `Civil Aviation`).
   - Specify **Subcategory** (`Fighter / Interceptor`, `Heavy Transport / Cargo`, `Tanker`, `UAV / Drone`, `AEW&C / Reconnaissance`).
   - Enter **Aircraft Model** (e.g., `Lockheed C-130H Hercules`), **Manufacturer**, and **Registered Owner / Air Force**.
   - Add optional **Intelligence / Verification Notes** (e.g., `Confirmed Royal Moroccan Air Force C-130H`).
6. Click **`[Save & Update Master Registry]`**. The panel and map update instantly.

#### Touchpoint B: Master Registry & Overrides Tab (User Preferences Window)
1. Open the **User Preferences Window** (`/adsb-data/user-preferences`).
2. Click the **`🛡️ Master Aircraft Registry & Overrides`** tab.
3. In this dedicated console, operators can:
   - **Search & Filter**: Search all user-verified records by ICAO HEX, Registration, Callsign, or Country.
   - **Add New Aircraft / Override**: Use the top form to pre-populate aircraft data into the master registry before an operation or mission.
   - **Edit Existing Overrides**: Click the `[Edit]` button in the table to modify aircraft attributes.
   - **Revert to Original Registry**: Click the `[Revert]` button to remove the custom override and restore original system database classification.

---

## 5. Best Practices & Operational Recommendations

1. **Watchlist Maintenance**:
   - Keep the watchlist focused on strategic high-value aircraft (e.g., foreign military transport, VIP transports, UAV reconnaissance).
   - Use the **Notes** field to specify mission identifiers, squadron names, or operational reasons for tracking.
2. **Master Registry Verification**:
   - Whenever an aircraft displays `(predicted)`, cross-reference its flight route, origin, callsign prefix, and tail registration.
   - Use the `[✏️ Verify / Edit]` modal to lock in confirmed data so the entire operations center benefits from verified intel on subsequent flights.
3. **Rule Threshold Calibration**:
   - For high-density border sectors, calibrate `border_proximity_km` between `30 km` and `50 km` to prevent excessive nuisance alerts while maintaining defense reaction buffers.
   - For loitering rules (`RULE-007`), set `duration_mins` between `45` and `60 mins` to distinguish standard commercial holding patterns from genuine surveillance orbits.
4. **Custom Rule Design**:
   - When building custom rules with multiple parameters, use `AND` logic to isolate specific tactical behaviors (e.g., `Callsign starts_with PAF` **AND** `alt_baro < 10000` **AND** `gs > 400`).
   - Test custom rules in a `Medium` severity setting before upgrading to `Critical` with automated email dispatches.

---

*Document generated for OSINT ADSB Flight Tracking Intelligence Platform.*

---

## 6. Known Issues (2026-10-03)

Found in the frontend audit (`docs/FRONTEND_AUDIT_2026-10-03.md`, IDs in brackets). Work around them until fixed:

| Area | Issue | Workaround |
|---|---|---|
| Rule Builder | Saving any rule reloads all rules and **silently discards unsaved edits on other rules** [AM7] | Save each rule before touching the next |
| Rule Builder | "Reset all rules" can report success even when the server rejected it [M14] | Reload the page and check the values |
| Rules / geofences (security) | The backend accepts rule updates, rule resets and geofence edits **without a valid admin login** (`get_optional_admin`) [§9.4], and the map's **Draw Geofence** is available to every user [AM25] | Treat rule state as editable by anyone who can reach the API until the backend is fixed |
| Geofences | The map and the Rule Builder both rewrite the whole GEO-001 rule; two people editing at once overwrite each other [AM25] | Coordinate geofence edits |
| Watchlist | Matching uses the **callsign as well as the hex**, so watchlisting one aircraft also stars any other aircraft later flying the same flight number [AM23] | Prefer hex-only entries |
| Watchlist / Registry | "Added by" and "Verified by" are hardcoded ("Dashboard User", "Admin/User", "Operator"), so there is no record of who made a change [AM22] | Note your name in the Notes field |
| Verify / Edit modal | While live, the form **resets every ~2.5 s**, and an unknown aircraft defaults to category **Military** [AM8] | Switch to History/paused mode before editing, and always set the category explicitly |
| Preferences window | "Edit" on a registry row doesn't scroll to the form; failed deletes and toggles show no error [AM26] | Scroll up manually; refresh to confirm deletes |
| Live map | Aircraft icons keep the heading they had when first drawn, and hover tooltips show first-seen altitude/speed [M5] | Use the side panel for current values |
| Notifications | An unread alert pops up again on every 10 s poll until marked read [AM10] | Mark alerts read, or tick "Disable Popups" |

