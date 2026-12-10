# GeoInt role rules

This guide reflects the simplified standard role model: User, Admin and Super admin. Scan access for a User is granted through a custom role's permissions.

Each person has one **standard access level** (User, Admin or Super admin) and may also have one or more **custom access profiles**. A profile is a bundle of capabilities; custom profiles let an administrator add only the extra actions that person needs. Place assignments separately decide which places they can see. During user creation or editing, select the standard level and any custom profiles, then review the combined **What this person may do** list.

## Standard roles and who sees them

| Role (shown in the admin console) | Internal name | Who it is for | Sees | Can change things? |
|---|---|---|---|---|
| **User** | `watchstander` | Someone who watches the places they were given and can add places | Assigned places, plus places they add | Can add places anywhere; cannot start scans by default |
| **OSM analyst** | `osm_analyst` | A User who also works with the OpenStreetMap border monitor (see below) | Assigned places, plus places they add; **and** the OSM monitor for the areas they watch | Everything a User can, plus adds, pauses and removes their own OSM areas; cannot start scans or change the schedule |
| **Admin** | `customer_admin` | The person who runs the system for the customer | **Every** place | Yes: users, places, scans, alerts, audit |
| **Super admin** | `platform_admin` | The vendor or a lead administrator | **Every** place | Everything an Admin can, plus the vendor-only tools, and can manage Super admin accounts |

| Who is assigning the role? | Standard roles offered |
|---|---|
| **Admin** | **User**, **OSM analyst**, **Admin** |
| **Super admin** | **User**, **OSM analyst**, **Admin**, **Super admin** |

**Adding a person.** When you are signed in through SNSF, *Add user* offers two kinds of account:
* **SNSF account (default).** GeoInt asks SNSF to create the account (username, e-mail, temporary password) using *your own* SNSF password, typed once in the dialog and never stored. SNSF only accepts this from an SNSF administrator and applies its own password rules. The person is registered in GeoInt at the same moment with the roles you chose, so they can sign in through SNSF → *Satellite Imagery* straight away. They can change the password in SNSF.
* **GeoInt-only account.** Stored only in GeoInt. It does not sign in through SNSF: the person opens the sign-in address shown after creation (`<GeoInt address>/?local=1`), uses the temporary password and must choose a new one.

Either way a User sees only the places you give them (*Edit regions*); until then the map shows none.

**One standard role per person.** Super admin already includes Admin, and Admin already includes User, so a person never keeps two standard roles. Saving *Edit roles* replaces the old one, and at every backend start anyone found holding both a higher and a lower standard role (for example Super admin and User) keeps only the higher one; each clean-up is written to the activity log (`access.role.redundant_removed`).

**Capabilities for one person.** Under *Add user* and *Edit roles*, open **What this person may do** and tick or untick any single capability (search and "select category" help). The choice is saved as that person's own custom role, shown as *Custom access: <username>*: it replaces the standard level for that person, keeps the place visibility the old level had (all places or only granted ones), and stays under any shared custom profiles the person also has. **Go back to what the roles give** drops it again. It is removed automatically when the person is deleted, and an Admin can only tick capabilities an Admin holds. Shared custom roles are changed under **User management → Roles → Edit**; the change applies to everyone who holds them.

The standard access level is chosen when a person is added and can be changed under **User management → Users → Edit roles**. Additional custom profiles can be selected there too, each with its own optional end date. An Admin is never offered the Super admin role; only a Super admin can assign it.

The standard roles are defined by the Fortress_SICD policy. Administrators can create custom access profiles by choosing capabilities under **User management → Roles → What this role may do**. Custom profile names are organization-specific, so this file lists the standard roles and every capability that can be used to compose a profile. Legacy role assignments are migrated to **User** at startup; place grants remain unchanged. To let selected Users start standard scans, assign a custom profile based on **User** with the scan permission.

## The OSM monitor and who may use it

The OpenStreetMap border monitor has two capabilities of its own, so it can be given to a person without anything else:

* `fortress_sicd.osm.view`: the **OSM monitor** panel on the map (next to Border scan) and its table under the map: changes, changesets and their XML, editors, past against now, alerts, exports. A person limited to their own areas sees only those.
* `fortress_sicd.osm.areas`: add, pause and remove the OpenStreetMap areas the person watches (their own ones).

The **OSM analyst** role holds both (on top of everything a User has); Admin and Super admin hold them through "everything". An ordinary **User no longer sees the OSM monitor**: give them the OSM analyst role (or a custom profile with the two capabilities). Running the monitor (Scan now, schedule, health, storage) is the **OSM operations** page in Administration and needs `geoint.scan.run` (Admin).

## Exact permission sets for the standard roles

| Role | Permission set |
|---|---|
| **User** (`watchstander`) | `fortress_sicd.workspace.tactical`, `geoint.imagery.view`, `geoint.changes.view`, `geoint.changes.review`, `geoint.changes.compare`, `geoint.assistant.use`, `geoint.alerts.view`, `geoint.alerts.ack`, `geoint.export`, `geoint.locations.create` |
| **Admin** (`customer_admin`) | All permissions except `geoint.gis.postgis` and `geoint.gis.ml_stitching` |
| **OSM analyst** (`osm_analyst`) | Everything a User has, plus `fortress_sicd.osm.view` and `fortress_sicd.osm.areas` |
| **Super admin** (`platform_admin`) | All 28 permissions |

User has **assigned-place** visibility. Admin and Super admin have **all-place** visibility. A custom role can add `geoint.scan.run` for users who should start standard scans; their targets remain limited to the places they can see.

## What each role can do

✔ = yes · — = no · *(sectors)* = only for the sectors assigned to that person

| What | User | Admin | Super admin |
|---|---|---|---|
| Map, mosaic timeline, satellite pictures | ✔ *(assigned and self-added places)* | ✔ | ✔ |
| See detected changes, trend analysis | ✔ *(assigned and self-added places)* | ✔ | ✔ |
| Open the review viewer and submit corrections | ✔ *(permitted results)* | ✔ | ✔ |
| Alerts: see them, mark them read | ✔ *(visible places)* | ✔ | ✔ |
| Ask the AI assistant | ✔ *(visible places)* | ✔ | ✔ |
| Download results (GeoJSON, Shapefile, PNG, ZIP) | ✔ *(permitted results)* | ✔ | ✔ |
| Add a place; it is automatically assigned to the person who added it | ✔ | ✔ | ✔ |
| Start a scan now | No, unless scan permission is added to a custom role | ✔ | ✔ |
| See scoped scan progress | No, unless scan permission is added to a custom role | ✔ | ✔ |
| Move, disable or remove places; add many from Excel; export the place list | — | ✔ | ✔ |
| Change the scan schedule, thresholds or satellite settings | — | ✔ | ✔ |
| Pause, cancel or resume scans | — | ✔ | ✔ |
| Border and region operations: run or set automatic schedules | — | ✔ | ✔ |
| Alert e-mails: who receives them, resend failed ones | — | ✔ | ✔ |
| User management: add, switch off, reset, assign roles and places | — | ✔ | ✔ |
| Read the activity log, corrections, system health, sign-in rules | — | ✔ | ✔ |
| Service accounts (keys for other programs) | — | ✔ | ✔ |
| PostGIS connections and the advanced image tools | — | — | ✔ |
| Manage **Super admin** accounts | — | — | ✔ |

## Sectors: which places a person sees

* A **User** sees the places an administrator gave them (one at a time, or as a **group** such as "Eastern Ladakh"), plus any places they create. They can add a place anywhere; this does not grant scan access. Alerts, the map, the trend and the assistant follow their visible-place list.
* **Admin** and **Super admin** see every place.
* **Whoever adds a place is recorded** (Places → *Added by*). The latest administrator edit is shown under *Last changed by*. Location and AOI changes are also recorded with the acting account in the operations audit trail.
* **Live scan progress follows the same scope.** Admin and Super admin see the full run: every place, its status and progress, overall counts and the current message. A User without scan permission cannot start scans or see scan progress. A custom User role with `geoint.scan.run` sees progress only for its visible places; counts are recalculated for that scope, and messages about other places are hidden.
* A newly added place appears to Admin and Super admin in **Places** immediately, with its creator, and in **Place & scan activity**. If a scan is already queued or running, adding a place does not change that run; an active place is eligible for the next scan.
* Give places under **Places & regions → Region groups** or **User management → Users → Edit regions**. A grant can have an end date.

New accounts default to **User**: they see assigned places and may add places anywhere, but cannot start scans. An administrator can add a custom profile such as **User + start scans** at creation or later under **Edit roles**, then set the person's places under **Edit regions**. A new custom profile starts with the User permissions, including adding places; the administrator can add or remove inner permissions in **What this role may do**. Scan schedule changes, pause/cancel/resume, and border or region operation runs remain restricted to Admin and Super admin.

### Scenario: User 1

1. An Admin creates **User 1** and leaves the default role as **User**. The Admin assigns **Place A** and **Place B**.
2. User 1 can view imagery, changes, alerts and downloads for Place A and Place B. User 1 can also add **Place C** anywhere on the map. Place C is automatically added to User 1's visible places, and Admin and Super admin can see who added it.
3. User 1 cannot start a scan, change scan settings, pause or cancel a scan, or run a border/region operation. Adding Place C gives User 1 access to that place; it does not give scan permission.
4. If User 1 needs to start scans, an Admin creates or selects a custom role from **User + start scans** and assigns it to User 1. That role keeps the User permissions and adds `geoint.scan.run`. With assigned-place visibility, User 1 can start a standard scan only for Place A, Place B, and places User 1 added, including Place C. User 1 still cannot pause/cancel scans or run border/region operations.
5. User 1 can be assigned other places later under **Edit regions**. Admin can see the full scan progress and audit trail; User 1 sees progress only for places in User 1's scope.

This is an example of the role model, not a real account or a live test.

## Who may open which admin screen

| Sidebar item | Screens | Needs this permission |
|---|---|---|
| **Overview** | Health, access, recent activity | See system health |
| **User management** | Users, Roles | Manage people and roles |
| | Sessions, Service accounts | See system health |
| **Places** | Locations | Add places (User) or manage places (Admin/Super admin) |
| | Regions | Choose who sees which places |
| | Border map | See scan status |
| | Map data | Change scan settings |
| **Scans & data** | Scan settings or Scan assigned places | Start scans (assigned places) or change scan settings |
| | Border & region scans | Admin/Super admin |
| | Data (are the pictures there?) | See scan status |
| | Alert e-mails | See system health |
| **Activity & review** | Corrections, Activity log, Place & scan activity | Read the activity log |
| **Account** | Password, devices, places you can see | Everyone |

## The permissions behind the roles

A role is a list of permissions. The current Fortress_SICD build defines 24 GeoInt permissions plus the monitoring-screen permission below. These are the inner switches available to standard and custom roles:

| Permission ID | Console label | What it allows and its limits |
|---|---|---|
| `fortress_sicd.workspace.tactical` | Use the monitoring screens | Open the Fortress monitoring workspace. Other permissions still control the data and actions inside it. |
| `geoint.imagery.view` | See satellite pictures | Browse the place list, mosaic catalog and satellite pictures within the person's place scope. |
| `geoint.changes.view` | See detected changes | Open permitted change runs, results, outlines, artifacts and trend analysis. |
| `geoint.changes.run` | Compare two pictures on demand | Start on-demand change detection for places the person may access. |
| `geoint.changes.compare` | Compare pictures and areas | Processing → Change detection: draw a polygon or upload GeoJSON and compare two dates, or compare two pictures you upload. Results are temporary and nothing is saved as a place. The User role holds it. |
| `geoint.changes.review` | Review and correct changes | Open the review viewer, correct outlines and submit corrected samples for permitted results. |
| `geoint.assistant.use` | Use the assistant | Ask the AI assistant questions, subject to the person's place scope. |
| `geoint.alerts.view` | See alerts | Open the alert bell, list, counts and details for permitted places. |
| `geoint.alerts.ack` | Mark alerts as read | Change the signed-in person's own alert read marks. |
| `geoint.alerts.config` | Change alert rules | Configure thresholds and request an alert evaluation. |
| `geoint.alerts.email` | Send alert e-mails | Send, retry or test alert e-mail and manage the related mail settings. |
| `geoint.export` | Download results | Download supported GeoJSON, Shapefile, PNG and ZIP results. The person must also have access to the underlying result and place. |
| `geoint.scan.view` | See scan progress | See permitted scan and operation status, targets and history; it does not grant permission to start a scan. |
| `geoint.scan.run` | Start scans | Run or preflight a standard place scan for places the person can access. Pause, cancel and resume are still limited to Admin and Super admin. Border and region operation runs have an additional Admin/Super admin role check. |
| `geoint.scan.configure` | Change scan settings | Change the automatic schedule, scan thresholds, model and related configuration. Switching automatic scanning on requires password confirmation. Border-operation automation also has an Admin/Super admin role check. |
| `geoint.locations.create` | Add places | Add a monitored place anywhere. The creator automatically receives access to that new place; this permission does not grant scan access. |
| `geoint.locations.manage` | Manage places | Edit or remove places, manage their AOIs, import place data, and create/edit/delete operation definitions. It does not bypass the Admin/Super admin role check for running border or region operations. |
| `geoint.catalog.sync` | Update stored pictures | Run catalog or data-store synchronization that updates stored imagery records. |
| `geoint.admin.users` | Manage people and roles | Invite, edit, disable, reset and assign roles to people; manage role definitions and access requests. The server still prevents an Admin from managing Super admin accounts. |
| `geoint.admin.regions` | Choose who sees which places | Create place groups and assign or remove place access for people. |
| `geoint.admin.audit` | Read the activity log | Read audit events and administrator review/correction records. |
| `geoint.admin.system` | See system health and sign-in rules | Open system health, sessions, service accounts, security settings and API documentation. |
| `geoint.gis.workspace` | Use all the map tools | Open the full GIS workstation and its menus. Individual GIS routes still require their matching permissions. |
| `geoint.gis.geoprocess` | Process map data | Use shared vector, raster, Whitebox, SQL and conversion routes. |
| `geoint.gis.postgis` | Connect to map databases | Configure or use PostGIS connections. Super admin only in the standard roles. |
| `geoint.gis.ml_stitching` | Advanced image tools | Use ML segmentation and image stitching/photogrammetry. Super admin only in the standard roles. |

Downloads and other protected resources generally require both the action permission and access to the specific place or result. A permission does not make every place visible by itself. Route-specific checks can add further limits; in particular, scan control and border/region operation limits above still apply even if a custom role includes a related permission.

## Custom roles: how to read and compose them

A new custom role starts with all **User** permissions, including adding places; it does not start with scan permission. An administrator can then change any switch in **What this role may do**. The place-visibility setting is separate: **assigned places** means each member sees their grants and places they add; **all places** means the role can see every place. Add `geoint.scan.run` only when members should start standard scans. Their scan targets remain bounded by their visible places. The server rejects an administrator's attempt to give a custom role permissions that administrator does not hold.

The role editor also offers starting presets: **User** (the default), **Assigned-place access** (removes place creation), **User + start scans** (adds `geoint.scan.run`), and **Start with no permissions**. These are starting points, not additional roles; the saved custom role's name and selected permissions determine its actual rules.

Some actions also have a hard role check in the server. Pause, cancel and resume controls for standard scans are Admin/Super admin only. Border or region operation runs, border ingestion and border-operation automatic schedules are also Admin/Super admin only, even if a custom role is given a related permission. A custom role can be granted permission to view or manage operation definitions, but that does not let it run them. The built-in roles give the global automatic scan settings only to Admin and Super admin; a custom role can receive `geoint.scan.configure` if its administrator deliberately grants that permission, and switching the scan on still requires password confirmation.

Custom access profiles are shown in their own group when adding or editing a person. Each can be selected alongside one standard access level; the capability summary combines the selected profiles. A custom profile needs a short ID (3–41 characters: lowercase letters, digits and `_`, starting with a letter) and at least one permission. A profile that still has people in it cannot be deleted, and changing a profile changes access for everyone who holds it at once. Standard User, Admin and Super admin profiles, by contrast, are fixed by the customer policy and cannot be edited in the role screen.

## Safety rules that apply to roles

* **One standard access level per person**, with optional custom access profiles. Changing the standard level replaces the previous one; custom profiles add only the selected capabilities.
* **Super admin is not offered to an Admin.** The Super admin role is hidden from every role list an Admin sees, and the server refuses it anyway.
* **You cannot switch off, delete, reset or sign out your own account** from the user list, and you cannot remove your own Admin role. Use **Account** for your own password.
* **The last Super admin** cannot be removed or switched off.
* **An Admin cannot manage a Super admin.** Only a Super admin can.
* **You can only give roles you may give.** Only a Super admin can give the Super admin role, and nobody can give a role that carries permissions they do not hold themselves.
* **Second approval (optional).** When the site turns on the two-person rule, giving someone an Admin or Super admin role needs a *different* administrator to approve it. Such a role cannot carry an expiry date. It is **off** in this deployment.
* **For the built-in roles, turning an automatic scan on** is limited to Admin or Super admin and requires them to type their own password again. A custom role can receive the scan-configuration permission if an administrator deliberately grants it; switching on still requires password confirmation. Turning scanning off needs no password. For people who sign in through SNSF, GeoInt asks SNSF to check the password and keeps nothing.
* **Passwords** (for accounts that have one): at least 10 characters, with an uppercase letter, a lowercase letter, a number and a symbol; not a common password; not containing the person's name or username; not one used recently.

## How people from SNSF get a role

People sign in once, in SNSF, and open **Satellite Imagery**. Their **SNSF role does not give them anything here**. The first time they arrive they wait for approval. An administrator approves them under **User management → Users**, chooses a standard access level and any custom profiles, and assigns their places. After that they are signed in automatically every time. If an administrator switches them off, they are signed out.

See also: [SICD_ACCESS_VIA_SNSF.md](SICD_ACCESS_VIA_SNSF.md) (how sign-in works), [ACCESS.md](ACCESS.md) (the access engine).
