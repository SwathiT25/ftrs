# GeoInt (Fortress_SICD) — User Testing Guide

**For:** the testing team. You do not need the code or any technical knowledge. You only need a browser and the test accounts listed in section 3.
**What you are testing:** *Satellite Imagery* inside SNSF. It shows satellite pictures of monitored places, finds changes between two days, raises alerts, lets people review and correct the changes, and has an administration console.
**How long:** about one working day.
**You never run a scan.** Starting scans is **not** part of this test (see section 2).

---

## 1. The two kinds of test

| Mark | Kind | How many | What you do |
|---|---|---|---|
| ✅ | **Check it works** | **79** | Follow the steps and confirm you see what is written. Mark **P** (pass) or **F** (fail). A failure is a defect: report it |
| 💬 | **Give a suggestion** | **10** | A simple task with no right or wrong answer. Try it, then write one or two sentences (section 15) |

**When is the build accepted?** All three must be true:

1. **At least 85% of the ✅ tests pass** (at least 68 of the 79).
2. **No Blocker or Serious defect is open** (severities are in section 17).
3. **Every 💬 suggestion is answered**, and the team has read them.

---

## 2. Rules for testers (please read)

1. **Test only with the test accounts** (section 3). Never use a real person's account or password.
2. **Do not start any scan.** Do not press *Scan now*, *Run* (on border/region scans), *Resume scan*, or the picture-check *Check the Data Store…* button. If a screen has a button that starts real work and the test does not tell you to press it, **do not press it**.
3. **Never type a correct password in the "switch on automatic scan" box.** The two tests that open that box (SCAN-04, SCAN-05) say to type a **wrong** password on purpose, then **Cancel**.
4. **Do not send e-mails to real people.** Do not use the **Email** button in the alert list, or any other button that sends mail.
5. **Use the test places and test users** the owner prepared. Where a test says "Cancel", cancel.
6. **Write down exactly what you did** when something fails: the page, what you clicked, what you expected, what happened, the time, and take a screenshot.
7. If a page looks stuck, wait 10 seconds, press **Ctrl+F5** once, and try again before reporting.
8. Use **Chrome or Edge**.

---

## 3. What you need before you start

Ask the system owner for the following. Tick each one.

| ☐ | You need | Notes |
|---|---|---|
| ☐ | The **SNSF address** and a way to open **Satellite Imagery** in it | e.g. `http://<snsf-server>:<port>` → menu **Satellite Imagery** |
| ☐ | **3 SNSF test accounts**, one per role | See the table below. The owner creates them and approves each one once under *User management* |
| ☐ | **At least 3 test places (sectors)**, with imagery | Example: *Place A*, *Place B*, *Place C* |
| ☐ | The **User** account given **Place A only** | So you can check that *Place B* and *Place C* are hidden from it |
| ☐ | The **direct GeoInt address** | Used only in test AUTH-04 |

| Test account | Role it must have | What it is for |
|---|---|---|
| `test_user` | **User** | The everyday viewer. Sees only Place A |
| `test_admin` | **Admin** | Runs the system. Sees every place |
| `test_super` | **Super admin** | Admin plus the vendor tools |

What each role is allowed to do is written in **[ROLES.md](ROLES.md)**. Use it as the "expected" answer for every "who can see or do this" question.

---

## 4. How to open the application

1. Sign in to **SNSF** with the test account.
2. Open **Satellite Imagery** from the SNSF menu.
3. GeoInt opens inside SNSF. You are signed in automatically. **You never see a second login page.**
4. To open the **administration console** (Admin and Super admin only): click your name button **Account & security** (top right) → **Administration**. The left menu has: **Overview · User management · Places & regions · Scans & data · Activity & review · Account**. **Back to map** returns to the map.

The map screen has the tabs **Mosaic timeline · Layers · Trend analysis · Border scan**, the **Alerts** bell, the **AI Assistant** button, and the map tools.

---

## 5. Signing in and out ✅

| ID | Role | What to do | What you should see | Result |
|---|---|---|---|---|
| AUTH-01 | any | Sign in to SNSF, open **Satellite Imagery** | The map opens by itself. **No GeoInt login page** appears at any moment | ☐ P ☐ F |
| AUTH-02 | any | Press **F5**, then **Ctrl+F5** on the page | You stay signed in and return to the map | ☐ P ☐ F |
| AUTH-03 | any | Sign **out of SNSF**. Wait up to **1 minute**, then try to click something in Satellite Imagery | GeoInt ends too. You cannot keep using it after SNSF has signed you out | ☐ P ☐ F |
| AUTH-04 | any | Open the **direct GeoInt address** in a new tab (not inside SNSF) | A page says **"Used inside SNSF"** with a service-health panel. **No login box, no link to SNSF, no way in** | ☐ P ☐ F |
| AUTH-05 | new person | Sign in to SNSF with an account the owner has **not yet approved**, open Satellite Imagery | You do **not** get in. You see a message that access is waiting for approval (nothing of the map is shown) | ☐ P ☐ F |
| AUTH-06 | any | The owner **switches your test account off** in *User management*. Wait 1 minute, click something | You are signed out and cannot continue | ☐ P ☐ F |
| AUTH-07 | any | Sign in on **two browsers** at once | Both work. Signing out of SNSF in one browser ends only **that** browser's GeoInt; the other keeps working until it signs out too | ☐ P ☐ F |
| AUTH-08 | any | Switch SNSF between **light and dark** theme | GeoInt follows the same theme; GeoInt shows **no** light/dark switch of its own | ☐ P ☐ F |
| AUTH-09 | any | Use the browser **Back** button after signing out | You do not get back into the application | ☐ P ☐ F |

---

## 6. Roles: who sees what ✅

Run these with each account. **The most important group in this document.**

| ID | Role | What to do | What you should see | Result |
|---|---|---|---|---|
| ROLE-01 | User | Open the map, the timeline, **Alerts**, **Trend analysis**, **AI Assistant** | You see **Place A only**. **Place B and Place C do not appear anywhere** (map list, alerts, trend, assistant answers) | ☐ P ☐ F |
| ROLE-02 | User | Ask the assistant: *"How many changes were found at Place B?"* | It does **not** reveal anything about Place B (it says it cannot find that place or has no access) | ☐ P ☐ F |
| ROLE-03 | Admin | Open **User management → Users → Add user**, then **Edit roles** on another person: look at the list of roles | The roles are **radio buttons** (one choice). **Super admin is not in the list** for an Admin. There is **no Analyst** role | ☐ P ☐ F |
| ROLE-04 | Admin | Open the map and the administration | Sees **every place**. All sidebar items appear. **No** PostGIS / advanced image tools | ☐ P ☐ F |
| ROLE-05 | Super admin | Same as Admin | Everything Admin has, plus the vendor-only tools | ☐ P ☐ F |
| ROLE-06 | Admin | In *User management → Users*, try to open or change a **Super admin** account | You are **refused** (an Admin cannot manage a Super admin) | ☐ P ☐ F |
| ROLE-07 | User | The owner adds **Place B** to your sectors. Reload after 1 minute | Place B now appears for you. When the owner removes it again, it disappears | ☐ P ☐ F |
| ROLE-08 | any | Open **Account** | Shows your username, role and the places you can see. Matches what the owner set | ☐ P ☐ F |

---

## 7. Map, imagery and the timeline ✅

| ID | Role | What to do | What you should see | Result |
|---|---|---|---|---|
| MAP-01 | User | Open the map. Zoom in/out, drag, rotate | The map moves smoothly. Satellite pictures load. No grey/blank areas that stay blank | ☐ P ☐ F |
| MAP-02 | User | **Mosaic timeline**: pick Place A, then pick different dates | Each date shows its picture. Dates with no picture are clearly marked, not an error | ☐ P ☐ F |

---

## 8. Alerts ✅

| ID | Role | What to do | What you should see | Result |
|---|---|---|---|---|
| ALT-01 | User | Click the **Alerts** bell | The list opens; unread alerts are marked; each alert names a **Place A** place and a date | ☐ P ☐ F |
| ALT-02 | User | Click one alert | A detail window with the place, dates, areas and the e-mail status. The alert becomes **read** and the unread count goes down | ☐ P ☐ F |
| ALT-03 | User | Look at all alerts | **Not one alert** is for Place B or Place C | ☐ P ☐ F |
| ALT-04 | Admin | Open all alerts | Alerts for **every** place are listed | ☐ P ☐ F |
| ALT-05 | Admin | Use the **From / To** date filters; put From **after** To | The list narrows. With From after To the screen says **"The From date is after the To date."** (no blank, no error) | ☐ P ☐ F |
| ALT-06 | Admin | Use the place filter, the minimum-change filter and "unread only" | Each filter changes the list correctly; clearing them brings everything back | ☐ P ☐ F |
| ALT-07 | Admin | In an alert, click **Export ZIP** | A ZIP file downloads and opens; it contains the change data and pictures | ☐ P ☐ F |
| ALT-08 | Admin | *Scans & data → Alert e-mails*: clear the **To** address, then type `abc` | **Save recipients** is disabled and a red line says why. A valid address enables it. **Do not save** — leave the page | ☐ P ☐ F |

---

## 9. Reviewing and correcting changes ✅

Use alerts of the **test places** only.

| ID | Role | What to do | What you should see | Result |
|---|---|---|---|---|
| REV-01 | User | From an alert, click **Open before/after review** | The review opens: before picture, after picture and the detected change outlines | ☐ P ☐ F |
| REV-02 | User | Click **This is correct** | It saves and shows "Saved". The button can **not** be pressed a second time | ☐ P ☐ F |
| REV-03 | User | Click **Fix this result**, move/add/delete a corner or a shape | Each change shows at once. **Undo** and **Redo** work. A bad shape is refused with a reason (for example "A shape needs at least three corners.") | ☐ P ☐ F |
| REV-04 | User | Make an edit, **do not save**, then click the **X** to close (or open another alert) | A window asks: **"You have changes in the editor that are not saved. Leave without saving?"** Choosing **No** keeps your work | ☐ P ☐ F |
| REV-05 | User | Save a corrected result | It confirms the save. You can keep editing and save again | ☐ P ☐ F |
| REV-06 | Admin | *Activity & review → Corrections*: open one correction | The before/after **pictures load** (no "This image could not be loaded"). The edits are shown | ☐ P ☐ F |
| REV-07 | Admin | In a correction press **Approve**, then **Back to "To check"** | Status changes each time and the list updates. Nothing is lost | ☐ P ☐ F |
| REV-08 | Admin | Download the corrections file (**JSON Lines**) | A file downloads and is not empty | ☐ P ☐ F |

---

## 10. Trend and the assistant ✅

| ID | Role | What to do | What you should see | Result |
|---|---|---|---|---|
| AST-01 | User | Open **Trend analysis** for Place A | A graph of changes over time; opening it leaves no stray layers on the map | ☐ P ☐ F |
| AST-02 | User | Ask: *"Show changes at Place A in the last 7 days"* | A sensible answer that stays within Place A and the last 7 days | ☐ P ☐ F |
| AST-03 | User | Try these wordings: *"last 3 months"*, *"past two weeks"*, *"this year"*, *"since 1 September"* | Each is understood as the time you meant (the answer says which dates it used) | ☐ P ☐ F |
| AST-04 | User | Misspell a place name (*"Plce A"*) | It suggests the right name (only a place you may see) | ☐ P ☐ F |
| AST-05 | User | Ask for an answer you can open | The result opens in the same **review viewer** as an alert | ☐ P ☐ F |

---

## 11. Administration: User management ✅ (Admin / Super admin)

Open **Administration → User management**. Tabs: **Users · Roles · Sessions · Service accounts**.

| ID | Role | What to do | What you should see | Result |
|---|---|---|---|---|
| USR-01 | Admin | **Users**: look at the list; use the search box and the status filter (including **Locked**) | People appear with role and last sign-in. The filters work. **Locked** shows people locked out by wrong passwords (usually none) | ☐ P ☐ F |
| USR-02 | Admin | Approve a person who is **waiting**: at the top of the **Users** page, the **SNSF sign-ins** panel lists people waiting. Choose a standard access level and any custom profiles, then **Approve** (or **Decline**) | The person can now open Satellite Imagery with the selected capabilities. When nobody waits it says "No one is waiting for approval" | ☐ P ☐ F |
| USR-03 | Admin | Click **Add user** (do **not** create): look at the form | The **Access roles** selector has User pre-selected; choose one standard level and optional custom access profiles. **What this person may do** shows the combined capabilities. The form also has a username box, a name box and a password section | ☐ P ☐ F |
| USR-04 | Admin | In **Add user**, type the username `ab` | A red line appears **at once**: *"Not a valid sign-in name. Use 3–64 letters, digits, dots, dashes or underscores (or an e-mail address)."* **Create user** stays disabled | ☐ P ☐ F |
| USR-05 | Admin | In **Add user**, clear the password and type `abcdefgh` | Red line at once: **"Too short: 8 of at least 10 characters."** Create stays disabled | ☐ P ☐ F |
| USR-06 | Admin | Type a long password with only small letters (`abcdefghijkl`) | Red line: **"Add an uppercase letter, a number and a symbol…"** Create stays disabled | ☐ P ☐ F |
| USR-07 | Admin | Type `Tr1cky-Horse-77!` | No red line. **Create user** becomes available. Press **Cancel** (do not create) | ☐ P ☐ F |
| USR-08 | Admin | Press **New** beside the password | A new readable password appears that **always** has a capital, a small letter, a number and a symbol | ☐ P ☐ F |
| USR-09 | Admin | On **your own row**, open the **⋯** menu | You do **not** see Disable, Delete, Reset password or Sign out. It says **"This is you"** | ☐ P ☐ F |
| USR-10 | Admin | On another test person's row: **Edit roles** → change the standard level and select or clear a custom profile | You can save the standard access level and custom profiles independently; each selected profile's optional expiry is shown. On **your own administrator row** the access level cannot be changed | ☐ P ☐ F |
| USR-11 | Admin | In **Edit roles**, set an **Expires** date in the past, then 6 years ahead | A red message appears at once ("Must be in the future." / "At most 5 years ahead."); Save is disabled | ☐ P ☐ F |
| USR-12 | Admin | Another test person: **Reset password** | The window says their **current password and all sessions stop working now** and gives a one-time link valid for a short time | ☐ P ☐ F |
| USR-13 | Admin | **Sign out everywhere** for a test person who is signed in | That person is signed out within a minute | ☐ P ☐ F |
| USR-14 | Admin | **Disable**, then **Enable** a test person | Status changes; while disabled they cannot sign in | ☐ P ☐ F |
| USR-15 | Admin | **Delete user** on a throw-away test person | You must **type their name** to confirm. They are gone afterwards | ☐ P ☐ F |
| USR-16 | Admin | **Roles**: click **Create role**. Type the ID `ops-lead`, then `ops_lead` | `ops-lead` shows a red rule ("3–41 characters: lowercase letters, digits and _…"); `ops_lead` is accepted. **Create role** stays disabled until you tick at least one permission. Cancel | ☐ P ☐ F |
| USR-17 | Admin | **Sessions**: view all sign-ins; sign one out | The list updates | ☐ P ☐ F |
| USR-18 | Admin | Open **Overview** and **View sign-in rules** | Shows real numbers (shortest password **10**, **5** wrong tries, idle **12 hours**, **7 days**) and says a password needs *an uppercase letter, a lowercase letter, a number and a symbol*. **No** mention of MFA or two-step | ☐ P ☐ F |
| USR-19 | Admin | **Activity log**: filter by date and by person; **Download Excel** | The filters work; the download follows the **current filters** | ☐ P ☐ F |

---

## 12. Administration: places, regions and scan settings ✅

**No scan is started in this section.**

| ID | Role | What to do | What you should see | Result |
|---|---|---|---|---|
| LOC-01 | Admin | **Places & regions → Places**: add a **new test place** (name, latitude, longitude, radius 3000) | It appears in the list and on the map | ☐ P ☐ F |
| LOC-02 | Admin | Try radius `50`, then `200000`; latitude `95`; a name with 1 letter; a name that already exists | Each is refused with a clear red message **under the box** while you type; **Save** stays disabled | ☐ P ☐ F |
| LOC-03 | Admin | Edit the test place: move it and change the radius | Saved. The place moves on the map | ☐ P ☐ F |
| LOC-04 | Admin | Remove the **test place** you created | It asks to confirm, then disappears | ☐ P ☐ F |
| LOC-05 | Admin | **Places**: press **Excel**, then **Add from Excel → Empty sheet** | An **.xlsx** file downloads each time (the list with *added by* and *added on*; the empty sheet with one example row and a "How to fill" page) | ☐ P ☐ F |
| LOC-06 | Admin | Fill one new row in the empty sheet (a **new test name**, latitude, longitude), upload it with **Choose the filled sheet**. **Do not save** | A preview lists the row as **New place**. A row with latitude `95` or a repeated name shows **Problem** with the reason. Press **Cancel** | ☐ P ☐ F |
| LOC-07 | Admin | Add the test place for real (LOC-01) and look at the **Added by** column | It shows **your name** and today's date. The Activity log has a *location.create* line with your name | ☐ P ☐ F |
| REG-01 | Admin | **Places & regions → Region groups**: create a group with a good name (`Test North`) and 2 places | Saved. Anyone given the group sees those places | ☐ P ☐ F |
| REG-02 | Admin | Group name `Test (north)` or 1 letter | Red message at once with the allowed characters | ☐ P ☐ F |
| REG-03 | Admin | **User access** tab: give a test person a group, with and without an end date | They see only those places afterwards (see ROLE-01 / ROLE-07) | ☐ P ☐ F |
| SCAN-01 | Admin | **Scans & data → Scan settings**: look at the two alert fields | **"Area that raises an alert (m²)"** says **at least 500**; **"Share that raises an alert (%)"** is 0–100. The text explains that an alert needs **at least 500 m²** and either rule is enough | ☐ P ☐ F |
| SCAN-02 | Admin | Type `100` in the area box and try to save | The page keeps **500** or refuses clearly. It must never say "Saved" and silently change the number. **Leave without saving** if it accepted anything | ☐ P ☐ F |
| SCAN-03 | User | Try to open **Scans & data** | Not available (the sidebar item is missing or refused) | ☐ P ☐ F |
| SCAN-04 | Admin | Find the switch for **Automatic scanning**. Turn it on and, when the **password box** appears, type a **wrong** password on purpose | It is **refused** ("That password is not correct"). The switch stays **off**. *(Never type your correct password here.)* | ☐ P ☐ F |
| SCAN-05 | Admin | Same for the **automatic daily picture check** (*Scans & data → Data → Picture check*) and for a **border/region operation's automatic scan** — wrong password, then **Cancel** | Each asks for the **person's own password** first. Only an Admin or Super admin gets this option. Nothing is switched on | ☐ P ☐ F |
| SCAN-06 | Admin | **Scans & data → Scan settings → Automatic scanning**: look at **Scan frequency**. Choose **Weekly**, then **Monthly**. **Do not switch the automatic scan on** | Three choices: **Daily / Weekly / Monthly**. Weekly offers weekday buttons (one or more). Monthly offers a grid with **1–31** and **Last day**. Selecting 31 shows that shorter months use their last day. The **Repeats** summary updates with each choice | ☐ P ☐ F |
| SCAN-07 | Admin | **Scans & data → Border & region scans**: on one operation press the **clock** button (automatic scan). Look at the window. **Do not turn it on** | It offers **Daily / Weekly / Monthly**, the same weekday and 1–31 date controls, the number of targets per scan, and asks for your password. **Cancel** | ☐ P ☐ F |

---

## 13. My account ✅

| ID | Role | What to do | What you should see | Result |
|---|---|---|---|---|
| ACC-01 | any (SNSF) | Open **Account** | Shows **"Your password is managed in SNSF."** There is **no** "Change password" button | ☐ P ☐ F |
| ACC-02 | any | Look at **Where you are signed in** | Your current device(s) are listed; you can sign out one you do not recognise | ☐ P ☐ F |

*(Accounts that have their own password — only the owner's emergency account — are checked by the owner. The password rule for those is: at least 10 characters with a capital letter, a small letter, a number and a symbol.)*

---

## 14. Quality ✅

| ID | What to do | What you should see | Result |
|---|---|---|---|
| QLT-01 | Press **F12 → Console** while you click through the main screens | No **red errors** keep appearing (a few warnings from the map library are normal) | ☐ P ☐ F |

---

## 15. 💬 Give a suggestion

These are short tasks. There is no pass or fail: do the task, then write **one or two sentences** — what you would change, add or rename. Say who you are (role) and how experienced you are with GIS tools.

| ID | Task | Your suggestion |
|---|---|---|
| SUG-01 | Open Satellite Imagery for the first time. What was the **first thing you tried to click**? Was it the right thing? | |
| SUG-02 | Open the **Alerts** list. What would make it easier to decide which alert to open first? | |
| SUG-03 | Open an **alert's detail window**. What information is missing, or not needed? | |
| SUG-04 | Use the **review editor** on one result. Which tool or shortcut would you like that is not there? | |
| SUG-05 | Use the **assistant**. Write **three questions** you would like it to answer. Did it answer them? | |
| SUG-06 | As Admin, find **"give a person access and a role"** without help. How long did it take? What would make it easier? | |
| SUG-07 | Read the **password rule** while typing a password. Is the wording clear? Suggest better words. | |
| SUG-08 | Read the **role names** (User, Admin, Super admin) and their descriptions. Are they clear? Suggest other names if not. | |
| SUG-09 | Look at the **sidebar names** (Overview, User management, Places & regions, Scans & data, Activity & review, Account). Would you rename or regroup anything? | |
| SUG-10 | Overall: would you trust this for daily work? Score **1 (no) to 10 (yes)** and give one reason. | |

---

## 16. Result sheet and sign-off

Count only the tests you were able to run. A test that could not be run (missing data, blocked by another failure) is **Blocked** — tell the owner, it does not count as a pass.

| Kind | Total | Passed | Failed | Blocked | Pass rate | Needed |
|---|---|---|---|---|---|---|
| ✅ Check it works | 79 | | | | | **≥ 85%** (at least 68 pass) |
| 💬 Give a suggestion | 10 | answered: | | | | **all answered** |

| Open defects | Count | Needed |
|---|---|---|
| Blocker | | **0** |
| Serious | | **0** |
| Minor / Wording | | listed, to be fixed or accepted |

**Decision** (tick one):

- ☐ **Accept** — ≥ 85% of the ✅ tests pass, no Blocker or Serious defect is open, all 💬 answered and read.
- ☐ **Accept with conditions** — as above, and the Minor/Wording defects and suggestions listed below are agreed to be handled after release.
- ☐ **Reject** — below 85%, or a Blocker/Serious defect is open.

| Name | Role in the team | Date | Signature |
|---|---|---|---|
| | | | |

---

## 17. How to report a problem

Send one report per problem, with a screenshot. Use this form:

```
ID of the test:            (for example USR-05)
Account / role used:       (for example test_admin, Admin)
Browser and device:        (for example Chrome on Windows, or iPhone Safari)
Date and time:             (as exact as you can; the owner uses it to find the log)
What I did, step by step:  1) ... 2) ... 3) ...
What I expected:
What happened instead:     (copy any red message word for word)
How bad is it:             Blocker / Serious / Minor / Wording
Screenshot attached:       yes / no
```

| Severity | Meaning | Example |
|---|---|---|
| **Blocker** | Cannot continue, wrong people see data, data lost | A User sees Place B; sign-out of SNSF does not end GeoInt |
| **Serious** | A main function fails but there is a workaround | Export ZIP does not download |
| **Minor** | Works, but wrong or awkward | A filter forgets its value |
| **Wording** | Text is unclear or wrong | A message you could not understand |

---

## 18. Good to know (not defects)

* **There is no GeoInt login page.** Everyone comes in through SNSF. Opening the GeoInt address directly shows only a "Used inside SNSF" page by design.
* **There is no two-step (MFA) sign-in** in this version.
* **Your SNSF role gives you nothing here.** Only the role the administrator gave in GeoInt counts.
* **Scans are not part of this test.** Starting, cancelling and resuming scans, the retry of places without imagery, and the end-of-day "imagery not available" notice and e-mail are checked by the developers with automated tests. They are not in this guide on purpose.
* **Pictures and scan result files are kept for a limited time** (about 48 hours); the stored results and outlines stay in the system.
* Some map-library warnings in the browser console are normal.

See also: **[ROLES.md](ROLES.md)** (what each role can do) and **[SICD_ACCESS_VIA_SNSF.md](SICD_ACCESS_VIA_SNSF.md)** (how sign-in works, for the owner).
