# ADSB v1.7 Release Document (Testing Version)

## Major Features Added/Enhanced in v1.7:
In addition to the features covered in the previous release, the following major platform capabilities and architectural improvements have been added or enhanced in v1.7:

### 1. Two-Tier Aircraft Verification with Admin Approval Workflow
* **Issue:** Unmoderated user edits could directly overwrite the Master Aircraft Registry without quality assurance or review.
* **Fix:** Introduced a staged verification queue (`aircraft_verification_requests`) with dedicated Admin Approve/Reject controls, atomic Master Registry commits, and live radar sync.
* **Where to Check:** **User Preferences → Master Registry Overrides** tab; submit an aircraft edit as a user, then view and approve it in the Admin approvals list.

### 2. Role-Scoped Verification Visibility & Submitter Attribution
* **Issue:** All pending verifications were globally visible without user isolation, and admin reviewers lacked submitter attribution.
* **Fix:** Enforced strict role-based data partitioning (non-admins see only their own pending submissions; approved records are global) with full submitter tracking (User Name, Role, Timestamp).
* **Where to Check:** **User Preferences → User-Verified Library** tab (for personal submissions) and **Admin Overrides View** (for submitter attribution details).

### 3. Indian Date Format (DD/MM/YYYY) Standardization Across Platform
* **Issue:** Date pickers, search filters, and table columns displayed in US `MM/DD/YYYY` format, conflicting with operational reporting standards.
* **Fix:** Standardized all date displays, inputs, query transforms, and audit logs across the application to Indian `DD/MM/YYYY` format.
* **Where to Check:** **Flight Recovery** tab date pickers, historical search inputs, and operational table columns.

### 4. Persistent Three-Tier Route Reconstruction for Tactical Sorties
* **Issue:** Military flights operating without filed ICAO flight plans showed blank or missing departure and destination information across sessions.
* **Fix:** Engineered a three-tier persistent route model: Tier 1 (Nearest operational airfields via telemetry fixes), Tier 2 (Exact Start Fix → End Fix coordinates), and Tier 3 (Sovereign country airspace transitions).
* **Where to Check:** **Overview Tab** in Flight Detail Panel; observe route details for military aircraft and verify data remains permanent across browser refreshes.

### 5. Navigation Typography & Intelligence Header Harmonization
* **Issue:** Navigation sidebar typography mismatched global application fonts, and the Intelligence module displayed an oversized title banner.
* **Fix:** Harmonized sidebar fonts with the global design system and refined the "Intelligence" title font scale and padding for sleek visual hierarchy.
* **Where to Check:** Navigation sidebar and the **AI Intelligence** view header.

---

## Customer Feedback Fixes:

### 1. Tabulated PDF and CSV Report Downloads - Feedback ID: 271
* **Issue:** User requested output to appear in a downloadable tabulated PDF window when selecting history for a specific region and date range.
* **Fix:** Enhanced Statistics archive with dedicated tabulated PDF and CSV report export engines supporting full regional and temporal filter criteria.
* **Where to Check:** **Statistics Tab →** Select region and date range **→** Click **"Export PDF"** or **"Export CSV"** in the table toolbar.

### 2. First Visible Signal Location vs. Origin Airfield Demarcation - Feedback ID: 266
* **Issue:** Initial transponder signal acquisition points were inaccurately treated as definitive airfield departure origins for unfiled military flights.
* **Fix:** Differentiated confirmed flight plans from signal intercepts by adding an "Estimated from signal" badge and explicit First Visible (Start) → Last Visible (End) GPS coordinates.
* **Where to Check:** **Overview Tab & Statistics Archive →** Inspect route column for tactical flights lacking civil flight plans.

### 3. Chatbot Context Persistence Across View Navigation - Feedback ID: 259
* **Issue:** Navigating between Dashboard, Statistics, or Watchlist tabs cleared active chatbot conversations, typed drafts, and table filters.
* **Fix:** Saved chatbot state in session storage, preserved Statistics filters during navigation, and added a "Track ➔" link beside callsigns to inspect flights without losing table context.
* **Where to Check:** **AI Intelligence / Chatbot →** Type a draft or question, switch tabs, and navigate back; click "Track ➔" in Statistics to open flight tracking.

### 4. Query Flight Priority & Background Selection Detachment - Feedback ID: 258
* **Issue:** Asking specific aircraft questions (e.g., AZS3772) in Chatbot included unrelated background map-selected aircraft in the AI response.
* **Fix:** Prioritized explicitly mentioned callsigns/hex IDs over background selections and added an interactive flight badge with a `[✕ Clear]` button to instantly detach active context.
* **Where to Check:** **AI Intelligence / Chatbot →** Select a flight on the map, observe the attached flight badge above the query bar, click `[✕ Clear]`, or query a different callsign directly.

### 5. Custom Geofence & User-Created Area Filter in Dashboard - Feedback ID: 257
* **Issue:** Custom user-drawn geofences and operational areas could not be selected as live radar filters on the main dashboard.
* **Fix:** Integrated saved user geofences directly into the "Search by Area / Geofence" dashboard dropdown, with strict user-level privacy and admin attribution.
* **Where to Check:** **Live Dashboard → Search by Area / Geofence** filter dropdown **→** Select any saved custom polygon to isolate radar traffic.

### 6. Tactical UAV Classification & Tracking (Maldives Operations) - Feedback ID: 253
* **Issue:** Searching for UAVs in Maldives over the past three months returned no data despite active tactical drone flights in the region.
* **Fix:** Integrated automated tactical UAV callsign signature recognition (e.g., mission GA5C at 200 ft) into the classifier, correctly routing military drones into the UAV/Drone category.
* **Where to Check:** **Dashboard & Statistics Tab →** Filter by Country: **Maldives** and Category: **UAV / Drones**.

### 7. Day-Wise Sortie Breakdown in Custom Historical Range - Feedback ID: 248
* **Issue:** Reviewing aircraft flight history required continuous manual scrolling to determine the number and details of sorties conducted each day.
* **Fix:** Redesigned the History tab with a unified date selector (ALL, Today, Custom) that groups sorties day-wise with sortie counts, color-coded legs, and airbase pairings.
* **Where to Check:** **Flight Detail Panel → History Tab →** Select "Custom" date range to view cleanly grouped day-wise sortie cards.

### 8. Airbase Route Surveillance Rules & Sortie Start/Finish Demarcation - Feedback ID: 247
* **Issue:** Rule engine lacked provisions for Airport-to-Airport monitoring, and multi-sortie days lacked distinct mission start and finish timestamps.
* **Fix:** Added origin/destination airbase selectors with regional ICAO prefix support ("OP" for Pakistan) in Rule Builder, and added explicit Start/Finish timestamps to History sorties.
* **Where to Check:** **Rule Builder → Add Condition →** Select "Take Off Airbase" / "Landing Airbase"; **Detail Panel → History Tab** to verify Start/Finish times.

### 9. Country-to-Country Takeoff & Landing Alert Rules - Feedback ID: 246
* **Issue:** Users could not set simple cross-border alert rules based on origin and destination country (e.g., monitor flights taking off from China and landing in Pakistan).
* **Fix:** Upgraded Custom Rule Builder with "Take Off Country (Origin)" and "Landing Country (Destination)" dropdown conditions backed by coordinate resolvers for unfiled sorties.
* **Where to Check:** **Rule Builder → Custom Rule Modal → Add alert condition →** Select "Take Off Country" and "Landing Country".

### 10. Route Persistence Across Browser Refresh (Y-20 Operations) - Feedback ID: 242
* **Issue:** Clicking Y-20 flight data displayed route airfields initially, but reverted to "unknown" upon page refresh or after several hours.
* **Fix:** Engineered persistent session storage and automatic nearest-airbase resolution to permanently lock derived route endpoints across browser reloads.
* **Where to Check:** **Flight Detail Panel → Overview Tab →** Select a tactical transport (e.g., Y-20), refresh the browser, and verify route remains fully populated.

### 11. Client-Side Page Freeze During Flight PDF Generation - Feedback ID: 239
* **Issue:** Clicking the PDF generation button on the flight detail panel froze the ADS-B interface completely and failed to download the dossier.
* **Fix:** Optimized the PDF rendering pipeline with asynchronous background chunking and memory cleanup, eliminating main-thread freezing, and validated Statistics table export.
* **Where to Check:** **Flight Detail Panel →** Click "Export Dossier / PDF", or click the PDF icon in the **Statistics** table row.

---

## Testing Team Remarks Fixes:

### 1. Blank / Dash Values (----) in Route Display (Japan, US & Thailand)
* **Issue:** Overview tab displayed blank/dash values for departure and destination details for aircraft operating in Japan, the United States, and Thailand.
* **Fix:** Implemented three-tier route engine that derives nearest operational airbases from initial/terminal telemetry fixes alongside exact coordinates and country borders.
* **Where to Check:** **Flight Detail Panel → Overview Tab →** Select aircraft in Japan, US, or Thailand to view populated airfields and coordinates.

### 2. Airfield vs. Flight Identification Code Resolution (VUBKK Code)
* **Issue:** Testing team questioned whether "VUBKK" appearing in the interface was an airport name or a flight callsign.
* **Fix:** Clarified that VUBKK is a domestic Indian landing ground code (Bhadbhut/Bharuch region, Gujarat) assigned by nearest-base heuristics; updated UI to present full location names.
* **Where to Check:** **Live Radar Map & Detail Panel →** Verify airfield tags display descriptive location names rather than raw 5-letter codes.

### 3. Flight Recovery Table & Filter Date Formatting
* **Issue:** Dates across the Flight Recovery module displayed in US `MM/DD/YYYY` format instead of Indian date format.
* **Fix:** Re-architected date formatters across the Flight Recovery tool (search inputs, recovery tables, operator allowances, and audit trails) to strictly render in `DD/MM/YYYY`.
* **Where to Check:** **Watchlist → Flight Recovery Tab →** Verify date pickers and table columns adhere to `DD/MM/YYYY`.

### 4. Official Email Alert Sender Dispatch Verification
* **Issue:** Testing team requested confirmation that Fortress alert emails are transmitted from the official designated email account.
* **Fix:** Validated production SMTP delivery from `fortress_alert@iitmpravartak.net` via Office 365 TLS with explicit "Fortress Alert" sender branding.
* **Where to Check:** **Enterprise Inbox →** Trigger test rule alert and verify received sender header is `fortress_alert@iitmpravartak.net`.

### 5. Tactical Transponder Latency & Initial Fix Operational Clarification
* **Issue:** Testing team requested operational rationale for route prediction when aircraft telemetry is captured mid-air.
* **Fix:** Documented that military aircraft frequently take off with transponders off and activate ADS-B mid-flight; nearest-airbase heuristic provides critical OSINT context while telemetry coordinates preserve exact signal contact points.
* **Where to Check:** **Flight Detail Panel → Overview Tab →** Telemetry Fix Coordinates (`Start Fix → End Fix`).
