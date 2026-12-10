# FORTRESS Intelligence Platform: Release Notes

**Release date:** 12/10/2026
**Covers:** all changes delivered since the previous release of 08/10/2026

## Highlights

- **New Translator module:** browse collected social posts with English translations, or translate any text live, including many Indian and regional languages.
- **Hybrid AI chat:** ask one question and get an answer drawn from both News and Social sources, with citations, live progress and conversation history.
- **Instability Analysis, Taxonomy v4.1:** filter events by a three-level topic tree and by country, open event details straight from the map, and set up "New events" and "Colour change" alerts.
- **Flight Tracking:**
  - map measurement, area and pin tools;
  - a rebuilt Pattern of Life with corridors on the map;
  - foreign-military alerting that uses real borders and raises an alert only on confirmed identity, with far fewer duplicate alerts.
- **Consistent dates and times everywhere:** dd/mm/yyyy and the 24-hour clock, in a time zone each user chooses per module.
- **Customer feedback:** 90 of the 188 items you logged are now resolved or in final testing (details in "Customer feedback" below).

---

# Part 1: What's new and improved

## Flight Tracking (ADS-B)

### New features
- Map tools: measure distances and bearings along a route, draw areas to see which aircraft are inside (with export and saved shapes), and drop pins from typed coordinates.
- Pattern of Life rebuilt: each aircraft's usual days, hours, cruising altitude and routes are learned from 30 days of activity. Deviations are flagged, and aircraft without enough history show "Not evaluated" instead of a false all-clear.
- Pattern of Life routes can be shown on the map, with a one-click zoom to them.
- Foreign military alerts redone: they are based on real country borders and sea limits, with one alert per sortie that is updated when the aircraft lands.
- Alerts are only raised when an aircraft's nationality and military status come from the data source or an operator. Guessed identities never trigger them.
- Live detection added or retuned for off-corridor flight, loitering, sudden altitude changes and fixed-wing aircraft near airbases. A follow-up notification is sent when a military aircraft lands.
- Flight list can switch between detailed cards and compact rows.
- Chatbot shows a live activity panel while it works, with copy buttons for your question and the answer.
- Chatbot understands follow-up questions ("what about August?", "its pattern of life") and shows how it read them.
- Chatbot answers questions over long periods (up to a year) instead of refusing, with a notice while a heavy query runs.

### Improvements
- Chatbot answers common questions much faster and shows all times in IST.
- Chatbot respects dates in your question (months, weeks, "yesterday", exact dates) and states the filters it used.
- Live flight list and map load far faster, and drawing many aircraft is smoother.
- History, search and statistics are faster, and out-of-date responses no longer overwrite newer results.
- Selecting an aircraft centres the map on it, with the detail panel kept clear, and clicking a history, anomaly or prediction row zooms to that position.
- The selected aircraft stays in the page address, so it can be reloaded or shared. Esc deselects.
- The live list keeps a stable order, so cards no longer jump while you reach for them.
- A map banner shows when categories are hidden and lets you show all. Default categories are now Military and UAV.
- The Watchlist button shows how many aircraft match.
- Clearer labels throughout (no raw values, no duplicated badges), clearer severity colours on anomalies, and alert pop-ups no longer cover the detail panel.
- Time bar uses server time and warns about a wrong PC clock, stale data or clock mismatch. The time zone list is complete.
- Statistics: clearer definitions, 50 rows per page, only feeds with data counted, and clearer data-health status.
- Alert severities now follow the Rule Builder settings, and disabled rules no longer raise alerts.
- Alert volumes drop sharply: one alert per aircraft and alert type in 6 hours (60 minutes for squawks).
- Rules treat the real outline of India as "inside India" instead of a rectangle, so foreign aircraft near the borders are now checked.
- Aircraft registry cleaned up of duplicate and bogus entries, and it no longer re-creates them.
- Pattern of Life and anomaly tabs give clearer empty states and show the current level from live altitude.

### Bug fixes
- Map flew to the start of the track instead of the aircraft you selected.
- The selected aircraft sometimes appeared twice in the live list.
- Emergency squawks (7500/7600/7700) were not being alerted on for foreign aircraft; they now always are.
- Several alert types were silently not firing or were mislabelled; they now work.
- Many alerts were wrongly marked critical regardless of settings.
- Foreign aircraft flights were counted twice and could not build history; they now map to their true identity, and past records are being corrected.
- Aircraft tracks no longer include other aircraft that share placeholder callsigns.
- Anomaly checks (route and altitude deviation) were not running; they now do. History and Anomalies tabs agree on counts.
- "999 km" now reads "distance unknown".
- Chat answers sometimes failed with "couldn't retrieve supporting evidence", and follow-up lists such as "list these 19" returned nothing.
- Conversations no longer end after a few exchanges or one long answer.
- Pattern of Life had stopped building profiles since 17/09 and could never flag deviations.
- Watchlist page is named Watchlist, case study dates follow dd/mm/yyyy, and the logo returns to ADS-B.

## Instability Analysis Dashboard

### New features
- Filter events by a three-level topic tree (domain, topic, category) with tick boxes and event counts per topic.
- Searchable country filter: type a name or code, tick several countries, and remove them with one click.
- Clicking a map cell or dot opens a popup beside it listing the events and article links behind it; click a row to see its metrics.
- Events now show actor names, and low-confidence labels are filtered out so the map is cleaner.
- New alert type "New events": get notified when newly labelled events appear in the cells you pick.
- New alert type "Colour change": get notified when a cell you watch gets worse (green, yellow, red).
- Alerts arrive as one digest per alert, with each event's headline, category, publisher link, place and time expandable.
- Create, edit, run instantly and preview alerts ("show what would alert, without sending"); choose recipients and see your own or everyone's alerts.

### Improvements
- Alert actions (create, delete) now require sign-in.
- Event list, metrics panel and map layout reorganised around the new popup.

### Bug fixes
- Cell averages are no longer inflated when several events share the same article link.

## Report Generator, Daily Digest & Alert Sessions

### New features
- Cancel button with a running timer on the Report Generator; cancelling really stops the search instead of finishing unseen, and leaving the page stops a running report.
- Alert Sessions edit form now opens inside the session's own card, so you do not have to scroll up.

### Improvements
- Schedules show the time zone they were set in, converted to yours.
- Run history in the Daily Digest shows send times in your chosen zone.
- Cancel button and controls follow light and dark themes correctly.
- Alert emails are protected against duplicate sends (one mail per alert).

### Bug fixes
- Tabs scroll again.
- The topic tree in Alert Sessions now selects and clears child topics correctly.

## AI Chat Assistants

### New features
- Combined "Hybrid" chat: one question answered from both News and Social evidence, with a News / Social / Hybrid picker in the message bar.
- Hybrid answers show live progress stages, consistent citation chips with platform, and a source list; you can cancel a running question.
- Hybrid chat remembers the conversation, including when you switch modes or answer a clarifying question.
- Chat history: browse, reopen and delete your past News and Social conversations.
- Ambiguous names are searched under both readings (for example a person's name and a similar word), and the answer says how it was read.
- Chat window now opens full width, can step down to half width (map stays usable) or collapse to a side tab, keeping your draft and running question.

### Improvements
- Date-specific news questions ("today", "last week", a given date) now respect the exact period asked.
- Searches wait longer before timing out, so fewer questions fail on heavy queries.
- "New chat" starts a fresh conversation; replies survive switching between News and Social.
- Clearer message when a conversation is busy.

### Bug fixes
- "Latest news" questions in Hybrid chat no longer fail with a server error.
- Open-ended time questions in News no longer fail.
- Hybrid answers no longer break when one source returns nothing.
- Cancelling or closing a Hybrid question frees the conversation immediately instead of blocking it for minutes.

## Translator

### New features
- New Translator page with two tabs: Posts Feed and Live Translator.
- Posts Feed: browse collected social posts, filtered by platform, source language, handle, channel, keywords and date range, with ready English translation.
- Live Translator: paste text, auto-detect or pick the source language, translate to English, copy the result, and reuse recent translations.
- "Translate" on any post sends it to the Live Translator.
- Wide language coverage, including many Indian and regional languages, and handling of mixed-language text and abbreviations.
- Shows translator availability status.

## Dates & Time Zones

### New features
- Every date now shows as dd/mm/yyyy and every time in 24-hour format, with the time zone named (for example "09/10/2026 14:05 IST"), across the whole platform.
- Choose your own display time zone per module from the clock button at the bottom of the navigation rail. The default is UTC and your choice is remembered per user.
- New date and time pickers replace the browser's own, so dates look and behave the same on every computer.

### Improvements
- Emails sent by the platform (Instability Analysis alerts, reports, digests, alert sessions, flight alerts, feedback notifications) use the same date and time format.
- The time zone panel stays fully on screen and its zone list scrolls.
- Exported spreadsheets keep the standard year-month-day format so they sort correctly.

## Feedback & Issue Tracking

### New features
- Edit an existing feedback entry from the Manage Feedback list, including its description, severity, module, answers and images.
- Select individual feedback rows and export only those to Excel.
- Survey charts on Feedback List-SPOC, following the module, raised-by and date filters you set.
- Feedback List-SPOC shows survey comments (improvements, good things, shortcomings), deadline date and resolution remarks next to each item.
- Audit Log: filter by feedback ID, select rows, see each change as "field: old to new" in plain words, and restore a deleted row.
- The feedback "page" field now offers Instability Analysis, News Media, Social Media, Social Monitoring, ADS-B Data, Satellite Imagery, Report Generator and Chat.

### Improvements
- "Priority" is now called "Severity", and "Developer remarks" is now "Resolution remarks", in the form, lists, audit log and help guide.
- Survey answers now appear with the feedback entry they belong to; the separate Survey List tab is gone.
- Feedback times are shown in India time (IST) everywhere, including notification emails.
- Feedback search and paging are faster on long lists.
- Navigation tooltips in the Feedback module no longer get cut off.

### Bug fixes
- Feedback serial numbers are correct and consistent, and earlier feedback entries and their images were restored.
- Feedback dates no longer shift between the form, lists and emails.

## Accounts & Administration

### Improvements
- Sign-in and registration: the phone number is now optional and accepts any format. Registration shows live feedback on password rules.
- Simpler password rule everywhere (sign-up, reset, profile, admin reset): 8 to 128 characters, with no required uppercase, number or symbol.
- Forgot password no longer reveals whether an email has an account; it always says a code will be sent if an active account matches.
- After signing in you return to the exact page you were on, including its filters.
- A brief network or server hiccup no longer signs you out; only an expired or invalid session does.
- Signing out clears your saved chat sessions so the next person on the same browser does not see them.
- User Management: password reset, email change, deactivate and delete now use proper dialogs with confirmation (reset asks you to type the password twice). Accounts and approvals can be searched, sorted and filtered.
- User Profile shows clear messages when security logs, module permissions or flight alert preferences cannot be loaded, instead of empty screens, and no longer shows another account's data after switching users.
- Admin User Tracking: each panel (roster, sessions, login history, module activity, chat usage) shows its own last-updated time or error, so one failing panel does not blank the others. Updates pause while the tab is hidden or a user detail is open.
- Date ranges in User Profile, User Management and Admin User Tracking use the new date pickers.

### Bug fixes
- A temporary outage of account verification now says "try again later" instead of wrongly reporting you as not signed in.

## Look & Feel and Navigation

### Improvements
- The platform is now branded FORTRESS (previously OSINT) on the sign-in, password reset and top bar.
- Navigation rail tooltips are no longer clipped by the scrolling icon list.
- Top-bar clock follows your chosen time zone and shows the date as dd/mm/yyyy.
- Theme toggle and top-bar buttons are keyboard and screen-reader friendly; the theme setting still works if the browser blocks storage.
- Module access: the rail and pages follow the same permission rules, so hidden modules stay hidden.
- Translator appears in the navigation rail for all users.
- Placeholder dashboards (Social Media, News Media, Night Light, Propaganda, Maritime) no longer show invented statistics, alerts or headlines; they now say operational data is not connected.

### Bug fixes
- Map outlines and country borders no longer fail to load (they were being blocked on the web server).

## Social Monitoring & Satellite Imagery

### Improvements
- Satellite Imagery is shown in a restricted frame and says clearly when the imagery service is unavailable.
- Social Monitoring is available to every signed-in user and signs you in automatically: administrators get full access, other users a view-only account. If automatic sign-in fails it says "Could not sign in to Social Monitoring" with the reason.

---

# Part 2: Customer feedback


Of the 188 items you logged, 90 are resolved or in final testing (Closed 56, Released 33, Testing 1), 34 are In Progress, 3 need your input (Clarification Required) and 61 are Not Started. By module: Flight Tracking 91 (Closed 50, Released 33, In Progress 6, Testing 1, Clarification Required 1), News Media 42 (Not Started 34, In Progress 5, Closed 3), Satellite Imagery Change Detection 28 (In Progress 20, Not Started 4, Closed 3, Clarification Required 1), Social Media 21 (Not Started 17, In Progress 3, Clarification Required 1) and Common Functionality 6 (all Not Started).

## Resolved in this release

**Flight Tracking**
- #1, #66: Fixed: map colours now follow threat level (red for alert/interest targets, amber for military and drones, green for others) instead of height.
- #2, #67: Fixed: the India map no longer carries the heavy blue highlight; a lighter outline is used.
- #3, #12, #16, #36, #37, #72, #75, #126, #128, #129: Added: the alert rules you specified (route deviation, uncorrelated tracks, parallel-to-border movement, foreign military entering or landing in monitored countries, own-country movements) with Indian aircraft inside India no longer alerting; alerts are only raised on confirmed identity.
- #13, #74: Fixed: alert severities set as requested (Critical for the listed rules, Medium for the rest; squawk 7600 dropped from the alert queue).
- #38, #80, #6, #11, #41, #43, #76, #179: Added: analyst rule builder, preference window and watchlist; the five priority aircraft were loaded and alerts fire when a watched flight appears.
- #130: Added: aircraft added by ICAO code, callsign or registration now alert as soon as they come on the air (in final testing).
- #178: Fixed: alerts are generated for flights flying over a geotag location.
- #4, #68, #127, #55: Fixed: Statistics and the AI chat now work and show the same data as the dashboard.
- #9, #73, #35, #53, #122: Fixed: chatbot prompts refreshed; the chat now shows aircraft model/classification, position and time.
- #5, #71: Added: the top ribbon is now a collapsible, dockable left-side menu.
- #10, #39, #69, #82: Added: selecting an aircraft draws its past flight path from its latest known origin, with waypoints.
- #52, #56, #167: Fixed: missing or inconsistent history between the dashboard, History page and AI chat; history loads much faster.
- #69, #144: Fixed: History search returns only the aircraft searched for (e.g. A400, NA062).
- #125, #132, #135, #138: Fixed: clicking a history row, track point or alert zooms to that location and highlights the matching row.
- #123, #124, #65, #169: Fixed: airbases and airports no longer clutter the map and appear only at closer zoom levels.
- #133, #172, #175: Added: measurement tools (distance, area) and a drop-pin option.
- #134: Fixed: the confusing "Border" label on aircraft tooltips is removed.
- #70, #58: Fixed: History coordinates can be viewed/downloaded and flight details no longer change on their own.
- #73, #74, #183: Fixed: times are standardised, shown to HH:MM:SS, with a more reliable time bar.
- #166, #182, #187, #163, #164: Fixed: connection errors and slow loading in History, search and the boundary layer.
- #162, #180: Fixed: data differences against Flightradar24 and an inaccurate aircraft position.
- #165: Fixed: a civilian Myanmar flight wrongly marked as military.
- #170, #177: Added: Anomalies tab for squawk and abnormality details, and a pop-up calendar for the History date.
- #176: Added: Pattern-of-Life corridors plotted on the map.
- #15, #147, #153, #174, #181: Closed: more origin/destination and military detail is shown where sources provide it; data on Chinese aircraft remains limited by source availability.
- #40: Closed as withdrawn (health monitoring dropped from requirements).
- #42, #57, #54: Closed.
- #59, #63, #64: Closed (no description recorded).

**News Media**
- #143: Fixed: the counts beside each country/category are explained (per-day worldwide count for the selected date).
- #148: Added: user-chosen threshold for the red "killed/wounded" alert level.
- #149: Added: option to minimise the metrics section so article content gets more space.

**Satellite Imagery Change Detection**
- #33: Closed: simplified interface without the upper toolbar and browser/layer fields.
- #140: Closed: imagery currently covers the 67 target coordinates you advised; other locations are planned.
- #146: Closed: map tile flicker on zoom to improve after the move to the permanent environment.

## In progress
- **Flight Tracking:** #77, #121, #168 airspace layers (ADIZ, air routes, economic zone); #131 abnormality alerts for civilian aircraft; #171 "inside India" status for aircraft in monitored zones; #173 alerts and 24-hour history for pre-defined flights.
- **News Media:** #62 headline/content mismatch; #141 tagging news to multiple locations; #142 duplicate links and scoring; #145 general time ranges in the AI assistant; #152 News/Social source filter.
- **Satellite Imagery Change Detection:** #24, #25, #28, #34, #93, #100 map and alert screen changes; #61, #78, #79, #83, #86, #87, #98, #107, #109, #136, #158, #159 false alarms, cloud handling and AI assistant behaviour; #104, #108 labelling and download controls.
- **Social Media:** #85, #150 restoring the option to add handles/keywords; #151 answering handle-specific questions.

## Needs input from you
- #114 (Satellite): which locations/dates look blurred, and what resolution do you need?
- #119 (Social Media): what should your own ontology contain and who maintains it?
- #154 (Flight Tracking): which specific airspace views or summaries would help most?
- #151 (Social Media): which handles should be confirmed as collected, and what status view do you want?
- Item #175 (drop pin): is the new pin tool what you needed, or should anything change?
- #80 (border status): an 11/10/2026 meeting note says "not a requirement" while it is marked Released; should we keep the change?

## Not started / planned
Counts: News Media 34, Social Media 17, Common Functionality 6, Satellite 4 (61 total; Flight Tracking 0). Themes: sentiment, trend and audience analytics; adding local news/social sources and handle management; alert rules and website/email alerts for keywords; scoring, colour-coding and topic-model explanations; golden datasets and annotation tools.

## From in-app surveys
- Addressed: History search showing non-matching aircraft (#144), and clicking an alert not zooming to the flight (#138).
- Addressed: Flightradar24 comparison mismatches and ADS-B chat gaps (Chinese military data is limited by sources).
- Addressed: duplicate alerts for the same flight, now limited to one per aircraft and type per period.
- Noted for upcoming work: News false "killed/wounded" alarms beyond the new threshold, duplicate links, wrong location tagging, and non-Western viewpoints.
- Noted for upcoming work: Social Media handle monitoring, handle-specific chat answers, and downloading PDF reports locally.
- Noted for upcoming work: Satellite false alarms (cloud, colour changes), AI assistant remembering previous questions, and terrain visualisation.
