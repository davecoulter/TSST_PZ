# 086: Group-based visibility for transients, photometry and spectra

- **Issue:** #86, with #88 (phase 5), #91 and #92 folded in; the PR closes all four
- **Branch:** `86-group-visibility`
- **Status:** Approved by Dave 2026-11-17 for phases 1–4 (phase 5 later). Phase 1 and phase 2 parts 1–3 committed; part 4 (legacy pages, URL sweeps) built, in review

## Why

STZ-PZ is to be shared with external users who should see only the data they're entitled to, including whether an unreported transient exists at all. Today:

- Transients have no visibility control: any logged-in user sees every transient and candidate.
- Photometry and spectra have `groups`, but "no group" means everyone sees them, and 18 read paths skip the rule anyway.
- Explorer lets any user run raw SQL.

## The rule

Everything here is decided (Dave, 2026-11-12 and 2026-11-17).

**Groups** are Django auth `Group`s, the same kind photometry and spectra already use. A reserved **`Public`** group, created by a migration, means "every logged-in user". An item may be in several groups, e.g. `Public`, `TSST`, or `TSST` + `COSMOS3D`. "No group" means **nobody** except superusers.

**Superusers** see everything. Nobody else bypasses the rule, not even internal staff: they're put in groups like everyone else.

**Transients** (candidates are transients and follow the same rule). Each user has one of three levels of access to a given transient:

| Level | When | What they see |
|---|---|---|
| **Full** | superuser, or in one of `transient.groups`, or `Public` is in them | Everything about the transient. Each photometry and spectrum still follows its own groups (below). |
| **TNS object** | not Full, but the transient has an `iau_name` | It shows in lists, search and counts. **Static facts are public once it exists:** the whole `Transient` row, its host, tags, aliases and web links. **Time-varying data and team metadata follow their own groups:** photometry, spectra, comments and follow-ups (below). Data matched to or imported from TNS's record is `Public` (see "Resolve on TNS"), and `obs_group` gives its provenance. |
| **None** | neither | No trace anywhere: lists, counts, badges, search, dashboards, API, exports and TNS pages. A detail URL returns a **404** page (below). |

**Photometry and spectra:** visible if the user is a superuser, or the item is in `Public`, or it's in one of the user's groups, **and** its transient is visible to the user at some level. The second half closes a hole: a `Public` point on a hidden transient would otherwise reveal that the transient exists. `PhotData`/`SpecData` follow their parent photometry or spectrum.

**Hosts:** have no groups of their own. A host is visible if at least one linked transient is visible to the user. Hosts with no linked transient (catalog-only) are visible to everyone.

**Comments and follow-ups** (`Log`, `TransientFollowup` and its observation tasks) get a `groups` field like photometry, under the same rule: visible if in `Public` or one of the user's groups, **and** what they're attached to is visible. The comment and follow-up forms get group checkboxes, with `Public` among them, pre-ticked with the author's data groups; at least one is required. Existing comments and follow-ups are set to `TSST` by the ETL step (#10). API parity: `Log` and `TransientFollowup` are exposed, so both serializers get `groups`, including their hand-written `create()`/`update()`, with an integration test.

**One detail page, data filtered:** the same `transient_detail` (and candidate) template for every level, with no sections hidden. The view and the endpoints the page calls for plots and images hand the template only what the user may see, and an empty section renders as it does today for a transient with nothing in it. Write controls (forms, edit links, tag buttons) appear only where `{% if user|can_edit:transient %}`.

**Role groups vs data groups:** Django already records the difference. A group that grants permissions is a role (today only "TNS Reporters"); a group with no permissions is a data group, so every existing and new group is a data group by default. `TransientService.data_groups()` is `Group.objects.filter(permissions__isnull=True)`, and only those can be put on data. The one rule this brings: don't give a data group permissions. To let a team do something extra, make a separate permission group (e.g. "TSST editors"), which is the usual Django practice anyway. No new model.

**Roles are Django permissions:** a role is a group that grants a custom permission, declared in `Meta.permissions`: one, `mutate_tns_metadata` ("Can mutate TNS metadata"), covering reporting and resolving, given to "TNS Reporters". Views use `@permission_required`, templates `{% if perms.YSE_App.mutate_tns_metadata %}`. This replaces #52's hand-written `tns_reporter_required` and reverses its amendment 19: superusers have every permission, so they pass without joining the group.

**The 404 page:** missing and hidden transients get the same well-formatted page: "No transient `<slug>` that you can see. It may not exist, or you may not have access. Ask your group admin." The status is 404 for both, so the response can't tell anyone whether the transient exists. A 403 was considered: TSST's names are opaque, but other groups' uploads may use J-names that encode coordinates. Old slugs kept as aliases (#29) resolve first, and then the rule applies.

**Uploads fail fast:** every path that creates a transient, photometry or spectrum needs at least one existing group, and is refused with a clear error otherwise. There's no default group and no fallback to the uploader's groups, because guessing now means repairing data later. **Uploaders may assign only data-rights groups they belong to, or `Public`.** Superusers may assign any data-rights group; nobody can assign a role group. A pipeline account is made a member of the groups it writes for, so it needs no exception.

**Resolve on TNS (#88, phase 5):** reporting to TNS does **not** make any of our data public by itself, and the #52 IAU write-back doesn't change any groups. Instead, one "Resolve on TNS" page does both jobs:
- **Look up (read-only):** TNS cone search on RA/Dec, falling back to the internal name, then `/api/get/object` with photometry. It works the same for transients reported by us, by others, before #52 or outside STZ-PZ.
- **Results, per transient:**
  - the proposed IAU name, or "no match", or the candidates when there are several matches or a name conflict (the #52 "name differs" logic; nothing is offered for writing in that case);
  - **matched points:** ours that match TNS's, on the same rule (date, band and magnitude within the tolerance); tick to make them `Public`;
  - **TNS points we don't have:** tick to import them, add-only, as `Public`, with `obs_group` = the TNS reporting group for provenance.
- **Apply:** nothing is written until the user clicks Apply. Apply sets the IAU name, flips the ticked points to `Public` and imports the ticked TNS points. The confirm step says that the transient becomes visible to all users as a TNS object (e.g. "AT 2026abc will become visible to all users").
- **Instruments and bands** for imported points: the reverse of #52's `"<telescope> - <instrument>"` match against the TNS values snapshot. A telescope, instrument or band we don't have is created from the snapshot, named as TNS names it, and a new telescope goes under a placeholder `Observatory` "From TNS". `sync_tns_values` (#52) remains the only sync. No model change.
- **Record:** each Apply writes one `TNSResolveAttempt` (new model): who, when, transient, outcome (matched / no match / conflict), the IAU name set, and the ids of the points made `Public` and imported. Lookups that aren't applied aren't recorded. It's not exposed through the API, the same as `TNSReportAttempt` (API parity: on purpose). It's a model change, so it ships with a migration and Dave runs `migrate`.
- **Where:** under the "TNS Integration" submenu (#12), a page listing the transients the user has Full access to with no IAU name (select a batch, "Look up"), and a detail-page button that opens the same page with that one transient. A batch is capped at about 25, and lookups run one after another, stopping early on a TNS rate-limit reply; the rest stay "not looked up yet".
- **Who:** users with Full access and the `mutate_tns_metadata` permission ("TNS Reporters"; superusers automatically).
- Photometry only. Importing TNS spectra is #90. It uses `YSE_App/tns_client.py` (#52), not the legacy `util/tnsAPI.py`, which calls outdated URL formats.

**The rule set for reads and writes** (Dave, 2026-11-17, reviews 8–9: set now, so every future metadata or mutating function follows it). Two separate questions:
- **Scope** (*which* transients and data): the group rule. It governs all reads.
- **Role** (*what* a user may change): Django permissions held by role groups. Reading and changing are distinct, so a team can have many members who only view and a few who curate.

| Action | Needs |
|---|---|
| **Read** | the group rule: the item's groups include `Public` or one of the user's, and what it's attached to is visible |
| **Comment** | seeing the transient (either level). The comment's groups are the commenter's own data groups and/or `Public`; comments may be `Public`. |
| **Curate**: change the transient's status (a follow-up request is a status change) or tags or fields; request follow-up; upload photometry or spectra; create a transient | the `curate_transients` permission ("Transient Curators") **and** membership in one of the transient's non-`Public` groups. Follow-up resources and data groups are limited to the user's own. Data can't be tagged `Public` this way. |
| **Release to `Public`** (a transient and its data) | a superuser, through group access in the admin (5b): the transient's admin page, or the "Set group access" action with `Public`. Also `Public` from the release paths: Resolve on TNS (`mutate_tns_metadata`, "TNS Reporters") and the #89 public-survey pipelines, which run as code, not as a user. |
| **Change a transient's groups** (who can see it), **create users and assign groups** | a superuser |
| **Delete** | by reach (review 13, below): a curator deletes what reaches only things they curate; anything site-wide is for superusers |
| **Edit or delete one's own comment** | its author, or a superuser (a curator can't delete another user's comment) |

**The two-axis principle** (Dave, 2026-11-18), for placing any action, now or later. Ask two questions: is it **additive**, or does it **change or remove** something? And **who sees the result**: only an audience the author chooses (the item has its own groups), or everyone who sees the transient (shared), or the whole site?

| | Only the author's chosen audience | Everyone who sees the transient | The whole site |
|---|---|---|---|
| **Additive** | anyone who can see the transient (a comment) | anyone who can see it (adding a tag; tags are moving off the main dashboard, #75) | harmless vocabulary: anyone (creating a tag label); instruments and bands: only as a side effect of the TNS integrations (`mutate_tns_metadata`), never via the API |
| **Changing or removing** | the item's author (editing one's own comment) | a curator of the transient (status, fields, removing a tag) | superusers (instruments, telescopes, bands, ...; deleting any tag) |

Data is the one deliberate exception: uploading photometry or spectra is additive and reaches only the uploader's chosen groups, but it needs the curator role, because data carries scientific weight and most users are viewers (Dave).

**Choosing a gate:** gate each action by the cost of a mistake. Reversible and audited actions go to a widely granted role; irreversible or outward-facing ones (publishing to `Public`, reporting to TNS, changing who can see a transient, deleting anything site-wide) go to a narrow role or to superusers.

**Deleting, by reach** (Dave, 2026-11-18, review 13): a curator may delete something when the deletion reaches only things they curate; once something outside their reach uses it, it's site-wide, and deleting it is for superusers. Irreversible but local is a curator's job; irreversible and site-wide or outward-facing stays with superusers. `TransientService.can_delete(user, item)` decides it, for the API's DELETE and the app's delete views alike (the API is no stricter than the page: the page itself uses the API for status and tags, and a login can make the same requests).

| Item | Who may delete |
|---|---|
| Follow-ups, observation tasks, aliases, web links, images | a curator of the transient (`can_edit`) |
| Photometry and spectra (and their points) | a curator of the transient, if **every** group on the record is one of theirs; a record also in another team's group or in `Public` is site-wide |
| A tag on a transient (removing it) | a curator of the transient |
| A tag itself, a PI | its creator, while every transient (for a PI: resource) using it is one they curate, none included; otherwise superusers. Tags made by ingest belong to a pipeline account, so they're superusers' |
| Observing resources | a curator in the resource's groups, while no follow-up outside their reach uses it |
| Comments | the author, or a superuser |
| Transients, hosts, instruments, bands, telescopes, groups, users | superusers |

Deleting photometry, spectra and tags isn't audited yet (auditlog covers only `Transient`): #94.

**Roles are groups that grant permissions**, set up in Admin → Groups, and given to a person through the Groups box on their user page; never by picking per-table permissions. Each role is a custom permission in `Meta.permissions` plus a migration that creates its group: "TNS Reporters" (`mutate_tns_metadata`) and "Transient Curators" (`curate_transients`). Nobody holds `curate_transients` at first, so after deploy only superusers can curate until people are added to the group (fail closed).

In `TransientService`, `can_edit(user, transient)` = superuser, or `curate_transients` and a non-`Public` group of the transient; `can_comment(user, transient)` = can see it; `can_change(user, item)` = its author or a superuser. Each gets the same thin adapters: the view decorator and form-view mixin, the template filter, and a DRF permission class. Seeing something but not being allowed to do it gives a 403; not seeing it gives a 404. Staff status plays no part. Observing resources (#91, pulled in) follow the same group rule: a resource needs a data group, and a follow-up request may use only resources in the user's groups.

## Part 3 design: the API and writes (agreed with Dave, 2026-11-17, review 11)

**3a, the API:**
1. **The default permission is `IsAuthenticated`.** The API root's list of endpoints and the schema (`api/schema/`) are `AllowAny`: anyone can see what the API offers, but no request returns data without credentials.
2. **Viewsets** get their `get_queryset` from `TransientService`: `TransientViewSet` (`visible_transients`), `HostViewSet` (`visible_hosts`), and every viewset hanging off a transient (comments, follow-ups, observation tasks, images, aliases, web resources, host photometry and spectra), through one small mixin that names the transient field.
3. **Related fields:** a `HyperlinkedRelatedField` subclass whose `get_queryset()` uses `request.user`. On a write, a link to a transient (or its photometry, follow-up, ...) is accepted only if the user may do that write: comment if they can see it (`can_comment`), curate if `can_edit`. Any other link gets the same "does not exist" error as a missing object, so hidden transients don't leak.
4. **Writable `groups` fields** accept only the user's own data groups. `Public` is allowed on comments only; data gets it through the release paths.
5. **A DRF permission class** does the per-object check: `can_edit` for transients and their data, `can_change` for comments and other added items.
6. **API parity:** `groups` on the Transient, Log and TransientFollowup serializers, including their hand-written `create()`/`update()`; a `groups__name` filter on transients; an integration test in `tests/integration` that writes `groups` and reads it back.
6b. **#92, folded in (Dave):** the `users` and `groups` endpoints (list and detail) become superuser-only through an `IsSuperuser` permission class (DRF's `IsAdminUser` checks `is_staff`, which 20 of 21 users have), and `UserSerializer` / `GroupSerializer` list their fields explicitly (`url`, `username`, `first_name`, `last_name`; `url`, `name`) instead of `__all__`, which returned password hashes, emails and permissions. The #86 PR closes #92.
7. **The curator role:** `curate_transients` on `Transient`, and migration 0020 creating "Transient Curators" with it. `can_edit` = superuser, or the role plus a non-`Public` group of the transient; plus `can_comment` and `can_change` (built before review 11, kept).

**3b, writes in the app:**
8. **Write views** get the matching check through the decorator or the form-view mixin: curating views (`transient_edit`, `candidate_tag`, status changes, add follow-up, add observation task, `delete_followup`) need `can_edit`; adding a comment needs `can_comment`; editing or deleting a comment needs `can_change`.
9. **Edit controls** in the detail and candidate templates sit behind the template filters (`can_edit`, `can_comment`), so users don't see buttons they can't use.
10. **The comment form** gets group checkboxes: the author's data groups pre-ticked, `Public` available, at least one required.
11. **The follow-up form** needs the curator role. It offers **and accepts** only resources in the user's groups (each resource field's queryset comes from `ObservingResourceService`, so the same filter decides both), and the request's status change goes with it (a follow-up request is a real status change). Its comment gets the follow-up's groups. `ObservingResourceService` uses `in_groups_q`; resources need a data group (#91; production has none to migrate).
11b. **Review 13 (Dave, 2026-11-18):**
   - Every app write view needs a login (`LoginRequiredMixin` on the form views, none of which had one), and gets its check by passing `request.user` to the form, whose `transient` / `followup` / resource fields are narrowed to what the user may write (`TransientService.writable`, the same as `RuleRelatedField`): anything else is "Select a valid choice", a 400, as on the API.
   - `ztf_forced_phot` needs only seeing the transient (public data), and its comment is `Public`; the button is **hidden until #89**, because its results came back through a cron phase 3 removes (#89 brings it back: button initiated, cron resolved).
   - `transient_edit` (a stub whose form never saves), `change_status_for_query` and the survey-field, survey-obs and on-call forms are superuser-only. The personal dashboard's remove actions (`remove_dashboard_query`, `remove_followup_notice`) need a login and act only on the user's own rows (they remove a pin or a subscription, never the query or telescope).
   - `delete_followup` is POST-only and uses `can_delete`.
   - Dashboard status dropdowns show only on rows the user can curate: one `Exists` annotation (`editable`) on the dashboard query, none at all for users without the curator role.
   - Every observing resource has at least one data group (no `Public`): the classical-resource and ToO forms get a groups field (curators; their own data groups), replacing the hard-coded `YSE`; the follow-up form offers only the user's resources.
   - Comment notifications (#93): `TransientService.users_who_can_see(log)` decides who may be emailed, and the existing email code uses it (`@mention` only if they can see the comment; `@channel`/`@here` = everyone who can see it). The SMTP settings are believed missing, so nothing is delivered today; #93 repairs delivery (email or Slack) and the hard-coded URL.
   - Candidate ingest's comment groups move to phase 3; the legacy `submit_to_tns` comment to phase 4.
12. **Comments and follow-ups made by code** get groups from where they come from (candidate ingest: the ingest's groups; the follow-up form: the follow-up's), never `Public` by default. Existing ones (105 comments, 0 follow-ups on production) are set in the ETL step. **Decided (Dave):** existing comments go to `TSST`, not `Public`; they're mostly the team's candidate vetting.

**Who writes the shared tables** (API and admin; review 12):

| Tables | Read | Create / change | Delete |
|---|---|---|---|
| Site-wide: instruments, instrument configs, config elements, telescopes, observatories, photometric bands | any logged-in user | superusers (the TNS integrations may add missing ones, never change them) | superusers |
| User-defined: transient tags, principal investigators | any logged-in user | create: any logged-in user; change: their creator, or a superuser | superusers |
| Obsolete YSE: survey fields, survey field MSBs, survey observations, on-call dates | superusers | superusers | superusers |
| Anything else not tied to a transient or host (a table added later) | any logged-in user | superusers (fails closed) | superusers |

Tagging a transient: adding a tag needs only that the user can see the transient; removing one needs a curator of the transient (the triage case: "Mark triaged" removes `New`, which ingest added) or a superuser. Recording who added a tag, and finer removal rules, are for #75. On-call dates may come back with automated alerts (e.g. Roman RAPID/RISE) and would get their own rule then.

## Scope

| # | Deliverable | Notes |
|---|---|---|
| 1 | **Model:** `Transient.groups` (M2M to auth `Group`) + migration | Schema migration, plus a data migration that only creates the `Public` group (`get_or_create`, reversible as a no-op). It assigns **no** groups to existing data: see #10. |
| 2 | **`TransientService`, upstream of the data services** | New `YSE_App/data/TransientService.py`, in the same style as `PhotometryService` and `SpectraService`, and the single home of the rule. **Group rule:** the existing `GetUserGroupQuery` moves here (superuser bypass, `Public`, the user's groups, no "no group" clause); the photometry and spectra services import it instead of defining their own. **Transients:** `visible_transients(user)` (Full ∪ TNS object), `full_access_transients(user)`, `access_level(user, transient)`, `get_visible_or_404(user, slug)`. **Anything hanging off a transient:** one helper, `filter_by_transient(qs, user, field='transient', level=FULL)`, plus a small DRF mixin so a viewset only declares its `transient_field`. Comments, follow-ups, images, tags, alternate names, tasks and hosts all use it, so there's no per-model copy of the rule. **Photometry and spectra:** their services add "its transient is visible" by calling `TransientService`. **Applying it to views:** decorators keep each URL to one line. `@transient_access(level='full'|'object', by='slug'|'transient_id')` loads the transient through `TransientService`, gives the 404 page, and passes the transient in. `@superuser_required` covers hidden pages. A matching mixin covers class-based form views, and the DRF mixin covers viewsets. The URL sweep checks that every route has one. |
| 3 | **Detail page and 404** | One template for every level, as in "One detail page, data filtered": the view builds comments and follow-ups from filtered querysets, the plot and image endpoints go through the rule (#5), and write controls sit behind `{% if user\|can_edit:transient %}`. The 404 page reworded from the existing `transient_not_found` (keeping its TNS lookup link), shown by the `@transient_access` decorator when `find_visible_transient` finds nothing. |
| 3b | **Model changes** + migrations | `groups` on `Log` and `TransientFollowup`; the `mutate_tns_metadata` permission, created in the migration (Django otherwise makes permission rows only after migrations run) and given to "TNS Reporters". |
| 4 | **The 18 known bypasses**, routed through the services | `candidate_views.py` (`candidate_stats`, `candidate_dashboard`, `candidate_section_context`, `photometry_epochs`); `tns_report.transient_fields`; `table_utils.py` (`order_by_display_name` ×7, `annotate_with_disc_mag`); `views.transient_summary`; `view_utils.py` (`spectrumplot`, `spectrumplot_summary` ×2, `spectrumplotsingle`). |
| 5 | **Every other read path** | The survey found direct queries in ~50 files. All user-facing ones go through the services (except the hidden legacy pages, open question 1): `views.py`, `view_utils.py`, `dashboard_sets.py`, `templatetags/transient_detail_extras.py`, `queries/yse_python_queries.py` (via `filter_query_results`), the `data_utils.py` GET endpoints (`get_transient`, `get_rising_transients*`, `get_*_transients_box`, `box_search`, `query_api`), and exports (`download_data`, `download_photometry`, `download_spectra`, `download_bulk_photometry`). The plots and images addressed by `transient_id` (`lightcurveplot_*`, `salt2*plot`, `spectrumplot*`, `finderchart`, `finderim`, `get_ps1_image` / `get_hst_image` / `get_chandra_image` / `get_legacy_image`, airmass, rise/set and moon angle) go through `TransientService` too: a hidden id gives a 404. **Saved queries on dashboards** (`query_api`, `transient_summary/<query>`, `UserQuery` links, including `python_query`): the stored SQL still runs on the `explorer` connection, but its rows never reach the user. `TransientService.filter_query_results(user, query)` reads only the transient `id` column from the result and returns `visible_transients(user).filter(id__in=ids)`. The grid is then built from that queryset with the standard dashboard columns, through the services, so a row shown at TNS-object level shows only TNS facts. A query with no transient `id` column is refused for non-superusers. `change_status_for_query` is superuser-only. **API viewsets:** `TransientViewSet` (`queryset = Transient.objects.all()` today) plus every viewset of a model hanging off a transient: `Log`, `TransientFollowup`, `TransientImage`, `TransientWebResource`, `AlternateTransientNames`, `TransientObservationTask`, `Host`, `HostPhotometry`/`HostSpectrum`, tags and additional info. Each gets its `get_queryset` from `TransientService`. **Writes** (`transient_edit`, `candidate_tag`, `add_transient_comment`, `add_transient_followup`, `add_transient_observation_task`, `delete_followup`, API `PUT`/`PATCH`) need Full access. Legacy YSE-only surfaces: see open question 1. |
| 5b | **Group access in the admin** (superusers) | Django-native, replacing the custom orphaned grid and release page. **One transient:** the `Transient` admin page (the detail page's "(edit transient, admin only)" popup, now superuser-only) shows `groups` and two `TabularInline`s, Photometry and Spectra: one row per record, with instrument, `obs_group`, number of points and date range read-only, and `groups` editable. Groups belong to the record, not the points. A warning label says that `Public` makes a record visible to every user; saving keeps its normal behaviour. **Many transients:** the admin's transient list with a "has no group" list filter and a **"Set group access"** action with a confirmation page: pick a group, add or remove it, and choose whether to include their photometry and spectra, and comments and follow-ups (for the one-time ETL). When `Public` is added, the confirmation spells out in red what every user will see. Reached from the left nav's Admin submenu ("Group access", the list pre-filtered). Changes are recorded in Django's admin history (`LogEntry`). |
| 5c | **"Resolve on TNS" (#88)** | Phase 5, as in "Resolve on TNS" above: the nav page and detail button, the read-only lookup, the results with match/import checkboxes, Apply, and creating instruments and bands from the snapshot. Tests use recorded TNS responses: a single match, no match, several matches, a name conflict, a rate limit, add-only import (an existing point is never changed), and Apply making the transient a TNS object. |
| 6 | **Upload paths, fail fast** | Required `groups` (≥1 existing group name; unknown names refused; only data-rights groups the uploader belongs to, or `Public`; never a role group): `data_utils.add_transient`, `add_transient_phot`, `add_transient_spec` (and their `*_util` helpers); the web form `upload_spectrum`; the candidate ingest endpoint (`candidate_ingest.py`); `scripts/ingest_candidates_cli.py` and `scripts/ingest_transients_cli.py` (new required `--groups`); the API serializers for Transient, TransientPhotometry, TransientSpectrum (validation plus the hand-written `create()`/`update()`); the admin (form validation needs ≥1 group). |
| 6b | **Legacy cron ingestion removed** | Every `CRON_CLASSES` entry that creates transients, photometry or spectra is taken out of `CRON_CLASSES` (the modules stay for now; deleting them is separate cleanup): `TNS_uploads.TNS_emails`, `QUB_data.*`, `Query_ZTF.AntaresZTF`, `Gaia_LC.GaiaLC`, `DECam_upload.DECam`, `YSE_Forced_Phot.*`, `YSE_observations.SurveyObs`, `rapid_classify_cron`, and the rest of the list once checked one by one. #89 covers rewriting the ones we need (ATLAS and ZTF forced photometry, tagged `Public`) as services that set groups. |
| 7 | **TNS** | The select page lists only Full-access transients. `tns_report.transient_fields` and the payload use only photometry the reporter can see (#4). The write-back doesn't touch groups: a transient becomes a TNS object by itself, because `iau_name` is set, and data goes `Public` only through "Resolve on TNS" (#5c). Results and history pages follow the transient rule. The legacy `submit_to_tns/<name>` URL becomes superuser-only. |
| 8 | **Explorer** | `EXPLORER_PERMISSION_VIEW` and `EXPLORER_PERMISSION_CHANGE` become `lambda r: r.user.is_superuser` (check the signature our django-sql-explorer version expects: request or user). Only superusers write, run and see raw results. Other users reach saved queries only through dashboard links, which are filtered (#5). The `explorer` DB user isn't filtered, which is fine because no raw row reaches a non-superuser. **Why ad hoc queries stay superuser-only for now:** even with only IDs consumed, a query can work as an oracle. "Visible transients `WHERE` their hidden photometry is brighter than 20" returns only visible IDs, yet reveals hidden data. User-written queries later need a DB user that can read only views already filtered by the rule (future issue). |
| 9 | **Tests** | Unit tests per surface with three users (in group A, in group B, superuser) and fixtures: an unreported transient in A, an unreported transient in B, a reported transient in A with `Public` and A-only photometry, an ungrouped transient. **Plus a URL sweep:** a test that walks every URL pattern (`urls.py` has 132) as the group-B user and checks that the A-transient's name, slug and coordinates never appear in any response (non-matching patterns are listed in an explicit skip list with reasons). That sweep is what stops a new page from skipping the rule unnoticed. A test that a saved query returning both A's and B's transients shows group-B users only B's. Integration test (API parity): write `groups` through the API, read it back, and check that an upload without groups is refused. |
| 10 | **ETL for existing data (not a migration)** | Done with group access in the admin (5b), rehearsed on the local production restore, then on production right after the deploy: put the TSST team (all 21 current users) in a `TSST` data group and the chosen people in "Transient Curators"; filter "has no group", tick, and set access (transients with their photometry and spectra; existing comments and follow-ups to `TSST`). `agentic_planning/086-group-visibility/etl.md` keeps a short read-only SQL checklist to confirm nothing is left without a group. Until it's done, ungrouped data is visible only to superusers: the rule fails closed, never open. |
| 10b | **Roles and release** | The `curate_transients` permission on `Transient` and a migration creating "Transient Curators" with it (part 3a). `can_edit` = superuser, or the permission plus a non-`Public` group. Observing resources follow the group rule (#91, pulled in): `ObservingResourceService` uses `in_groups_q`, resources need a data group, and follow-up forms offer only the user's (part 3b). Releasing to `Public` is part of group access in the admin (5b). |
| 11 | **Docs** | User docs in `docs/`: groups, `Public`, data groups vs role groups (don't give a data group permissions), what outside users see of a TNS object, required groups on upload (CLI and API examples). |
| 12 | **Navigation** (`templates/YSE_App/base.html`) | The sidebar is AdminLTE 2 with `data-widget="tree"` already on it, so submenus are `li.treeview` + `ul.treeview-menu`; no new library. **TNS Integration** (`mutate_tns_metadata` permission: "TNS Reporters", and superusers automatically): Resolve on TNS (phase 5), Report to TNS (the existing select page), and **TNS status**, which replaces "TNS reports". The status page lists report attempts and resolve records (`TNSResolveAttempt`) together, newest first, with a filter by kind, and follows the transient rule. **Admin** (superusers only): Django admin, Groups & users (a direct link to `admin/auth/group/`, since sharing is all about groups), Group access (#5b: the admin's transient list filtered to "has no group"), and Query Explorer. The flat "Admin" and "Query Explorer" links are no longer shown to everyone. |

Out of scope:
- Group management UI: groups and memberships are managed in the Django admin by superusers.
- Login credentials and API tokens (#17).
- A "release approval" state for TNS (decided: reporters send only what they can see).
- Rewriting the ATLAS / ZTF forced-photometry ingesters (#89).
- Importing TNS spectra (#90; phase 5 imports photometry only).
- `YSE_App/util/scrub_private_data.py` and other offline scripts that aren't reachable from a URL or cron.

## Design notes

- **Fail closed.** Anything that the rule doesn't cover, or that has no group, is visible only to superusers. Nothing ever becomes public by accident.
- **Why tag TNS data `Public` instead of special-casing it:** the photometry and spectra rule stays one rule. Points matched to or imported from TNS are visible to all because someone ticked them `Public` in "Resolve on TNS", and `obs_group` already records who they came from.
- **Querying TNS objects:** `visible_transients(user)` = `Q(groups in user's groups or Public) | Q(iau_name__isnull=False) & ~Q(iau_name='')`, with `.distinct()`. Superusers get `.all()`. Pages that show internal data (notes, follow-ups, tags) use `full_access_transients`.
- **Performance:** the M2M join plus `distinct()` on the big dashboard tables. Check the query count and time on the local production restore, and add an index if needed.
- **API parity** (`CLAUDE.md`): `groups` is exposed. It's added to `TransientSerializer`, *including* the hand-written `create()` and `update()`; a `groups__name` filter on `TransientFilter`; no new model, so no new `*-detail` route; and an integration test that writes it and reads it back.
- **Dependencies:** none. Django auth groups and the existing services only; no image change.

## Acceptance criteria

- [ ] A user in group A sees no trace of an unreported transient restricted to group B anywhere: lists, counts, badges, search, dashboards, API, exports and TNS pages. Its detail URL gives the 404 page.
- [ ] A missing slug and a hidden slug give the same 404 page and status.
- [ ] A transient with an `iau_name` is visible as a TNS object (its TNS facts and `Public` data) to users outside its groups. Its other photometry, spectra, notes, comments, tags and follow-ups stay hidden from them.
- [ ] Photometry and spectra follow one rule on every page, plot and API path, including "its transient must be visible". No user-facing code queries them directly. The rule lives only in `TransientService` and the two data services that call it.
- [ ] **URL sweep:** a test visits every URL pattern as a user outside group A, and the name, slug and coordinates of A's unreported transient appear in none of the responses. Every skipped pattern is listed with a reason.
- [ ] "No group" is visible only to superusers. The admin's "has no group" filter lists every transient with no group, for superusers.
- [ ] Every upload path (web endpoints and form, candidate ingest, both CLIs, API, admin) refuses a transient, photometry or spectrum without a valid group, or with a group the uploader isn't in, with a clear error.
- [ ] Writes need a superuser or a member of one of the transient's non-`Public` groups, decided by `TransientService.can_edit` alone; the filter, decorator, mixin and DRF permission only call it. Seeing but not editing gives a 403.
- [ ] Every URL needs a login: the logged-out sweep gets a login redirect (or 401/403 on the API) everywhere except the listed exceptions.
- [ ] The API's default permission is `IsAuthenticated`; only its schema/docs and root are open without credentials.
- [ ] Comments and follow-ups carry groups and follow the same rule; their forms require at least one group (checkboxes, `Public` included, pre-ticked with the author's data groups); the API writes and reads `groups` on both.
- [ ] Role groups (groups that grant permissions) can't be put on any data; every group without permissions is a data group.
- [ ] TNS pages use the `mutate_tns_metadata` permission; superusers pass without joining "TNS Reporters".
- [ ] For a user who sees a transient as a TNS object, its detail page and the plot and image endpoints it calls contain none of its private photometry, spectra, comments or follow-ups (checked by the URL sweep).
- [ ] A TNS report changes no groups. The report form uses only photometry the reporter can see.
- [ ] **Resolve on TNS (#88):** from the nav page (batch) or the detail button, a lookup writes nothing.
  - Results show the proposed IAU name (or no match, or candidates for a conflict), our points matching TNS's, and the TNS points we don't have.
  - Apply sets the IAU name, makes only the ticked matched points `Public`, and imports only the ticked TNS points, add-only, as `Public`, with instruments and bands from the snapshot.
  - Conflicts write nothing, and the rate limit stops a batch cleanly.
  - It's open only to Full-access users with `mutate_tns_metadata` (superusers automatically).
  - Each Apply leaves a `TNSResolveAttempt`, shown on the TNS status page.
- [ ] The sidebar has a "TNS Integration" submenu (Resolve, Report, Status) for users with the TNS permissions (superusers automatically), and an "Admin" submenu (Django admin, Groups & users, Group access, Query Explorer) for superusers only. No other user sees Admin or Explorer links.
- [ ] Explorer, `change_status_for_query` and the legacy `submit_to_tns` are superuser-only. Saved queries linked to a dashboard (`personaldashboard`, `transient_summary/<query>`, `query_api`) show only the transients the user may see, through `filter_query_results`. A query with no transient `id` column is refused for non-superusers.
- [ ] The legacy YSE-only pages in open question 1 are superuser-only.
- [ ] Legacy cron ingesters are out of `CRON_CLASSES`, and #89 is filed for the ATLAS/ZTF rewrite.
- [ ] The ETL queries run on the local production restore. Dave has assigned groups there, and the visibility checks pass on that copy.
- [ ] `ruff check .` passes; unit tests and the API integration test pass.

## Verification

- `python manage.py test YSE_App` with the local MySQL test account (see `local-unit-tests` notes).
- On the local production restore: run the migrations, then the ETL queries; assign groups; log in as a superuser, a group-A user, and an outside user, and click through the dashboard, candidate dashboard, search, detail pages (reported and unreported), TNS pages and the API browser.
- `tests/integration` against the local stack, for the API parity test.

## Open questions

1. ~~Legacy YSE-only surfaces~~: decided (Dave), all hidden (`@superuser_required`). Follow-up and the observing calendar come back later, modeled properly, in their own enhancement. The list:
   - YSE survey planning: `yse_home`, `yse_planning`, `yse_fields`, `yse_sky`, `select_yse_fields`, `move_yse_field`, `msb_detail`, `yse_pointings*`, `adjust_yse_pointings*`, `yse_msb_change`, `view_yse_fields`, the `toggle*`/`get*Verts`/`initDraw*` helpers, `return_serialized_transients`.
   - Observing: `calendar`, `observing_calendar`, `too_calendar`, `yse_observing_calendar`, `decam_observing_calendar`, `yse_oncall_calendar`, `observing_night`, `yse_observing_night`, `too_requests`, `download_target_list`, `download_targets_and_finders`, `followup`, and the resource/survey/on-call forms.
   - Ingest and other: `add_yse_survey_obs`, `add_yse_survey_fields`, `add_gw_candidate`, `ztf_forced_phot`, `dashboard_example`, `archived`.
   - **Revised (Dave, 2026-11-18, before part 4):** the general observing pages stay open, because since 3b they follow the group rule (each user sees their groups' resources and follow-ups), and that lets them be tested as resources get added: `observing_calendar`, `too_calendar`, `observing_night`, `too_requests`, `download_target_list`, `download_targets_and_finders`, `followup`. Writes on them already follow the rule set (curators, their groups; deleting by reach). `archived` is the #40 Archived-status dashboard, filtered since 2a: it stays until #75 reworks the lifecycle. Everything else above (YSE survey planning, the YSE calendars and nights, YSE ingest, `add_gw_candidate`, `dashboard_example`, `ztf_forced_phot`) is hidden.
   - **Not hidden:** `personaldashboard` renders the dashboard-linked queries ([views.py:187](YSE_App/views.py#L187)), so it stays and gets the filtered queries (#5).
   - The static `surveypages` (survey, news, team, contact, acknowledgements) show no data and stay open, logged out too (Dave: they're metadata); the logged-out URL sweep lists them as exceptions.
2. ~~Legacy cron ingesters~~: decided, see #6b.
3. **Hosts with no linked transient:** there's no host detail page, but hosts can still be reached through `/api/hosts/` and `get_host/<ra>/<dec>/<sep>`, and both return coordinates. A host linked to a hidden transient gives its position away, so `get_host`, `/api/hosts/` and host photometry and spectra omit hosts whose linked transients are all hidden from the user. Catalog-only hosts (no transient): decided (Dave), visible to everyone, as catalog galaxies with nothing proprietary; easy to tighten later.
4. ~~Editing~~: decided, Full access for every write; otherwise an admin. Checked on the production restore (2026-11-17): 20 of 21 users are staff, 9 are superusers, and no model permissions have been granted to any user or group, so the admin is in practice superuser-only. **Before sharing:** the 9 superusers bypass every group, so check that list.
5. ~~Group membership on upload~~: decided, only one's own groups or `Public`.
6. ~~Delivery~~: decided, one PR built in phases (commits): 1 `TransientService`, model and rule + tests → 2 read paths, writes and the URL sweep → 3 uploads and the cron removal → 4 group access in the admin, TNS report changes, Explorer, docs → 5 "Resolve on TNS" (#88). The PR closes #86 and #88.
7. ~~Who may run "Resolve on TNS"~~: decided (Dave), users with Full access and the `mutate_tns_metadata` permission (given to "TNS Reporters"; superusers automatically). Making data public is publishing, like reporting.
8. **Match tolerances for "Resolve on TNS"** (the same rule decides "matches ours" and "we don't have it"): decided (Dave), set them empirically. Start from 0.01 d / same band (via the #52 filter map) / 0.05 mag for photometry, and 0.01 d / same instrument for spectra. Compare against our reported transients on the production restore, then adjust and record the values here.

## Log

- **2026-11-17:** Requirements settled with Dave (see "The rule"). Changes to the issue text: (a) existing data gets its groups from a manual ETL step, not a Django data migration; (b) hidden or missing transient → one well-formatted 404 page (a 403 was discussed; Dave was fine with either); (c) a reserved `Public` group replaces "no group" as the way to share with everyone.
- **2026-11-17 (plan review 1, Dave):** Only TNS-reported data goes `Public`, picked by the user after matching it to TNS's record ("Match TNS"), not automatically at write-back. `TransientService` is the upstream service, and every related model routes through it. A superuser-only orphaned grid for ungrouped transients. Legacy cron ingestion is removed, with an issue for rewriting ATLAS/ZTF forced photometry. Writes need Full access, and admins fix other people's uploads. Uploaders assign only their own groups. One PR, in phases. Found during review: `query_api` and dashboard queries run saved Explorer SQL, so they're locked down with Explorer.
- **2026-11-17 (plan review 2, Dave):** Dashboard-linked queries stay available, with their results filtered down to visible transients by `TransientService.filter_query_results` (Dave's idea). Legacy pages are hidden. Hosts linked only to hidden transients are omitted. Decorators and mixins apply the rule per route. Match tolerances are set empirically. On the production restore, a `Public` group already exists (the migration uses `get_or_create`), along with 12 legacy YSE groups with 1 member each. "Match TNS" is open to Full-access TNS Reporters plus superusers. The ATLAS/ZFPS rewrite is filed as #89: public data, always tagged `Public`. `personaldashboard` stays visible, because it renders the filtered queries. Catalog-only hosts stay visible to everyone. Every open question is now decided.
- **2026-11-17 (plan review 3, Dave):** #88 ("Resolve on TNS" button) is folded in as phase 5, because "Match TNS" was most of it: one fetch, one matching rule, one page. It's a left-nav batch page plus a detail-page button. The lookup is read-only, and Apply writes: the IAU name, `Public` on ticked matches, and add-only import of ticked TNS photometry. Imported instruments and bands come from the TNS values snapshot (#52's label match reversed, creating what's missing). Photometry only; TNS spectra become a follow-up issue. It uses `tns_client.py`, not the legacy `tnsAPI.py` that #88 suggested.
- **2026-11-17 (plan review 4, Dave):** TNS spectra import filed as #90. A "TNS Integration" submenu (Resolve, Report, Status), with a new `TNSResolveAttempt` model so the status page shows resolves next to reports. An "Admin" submenu for superusers only (Django admin, Groups & users, Explorer, Orphaned transients). The calendars stay out of it: they're YSE-era pages, hidden under #86, and come back with the follow-up/observing enhancement.
- **2026-11-17 (phase 1 build):**
  - Group checks are subqueries on the M2M table (`pk__in` the through rows), not joins, so no `.distinct()` is needed and the querysets stay safe to count, annotate and order.
  - The photometry and spectra rule is `TransientService.authorized_data()`. The two services keep their public function names (about 30 call sites), and both copies of `GetUserGroupQuery` are gone.
  - `get_visible_or_404` became `find_visible_transient(user, slug)`, which returns None like `find_transient`. Rendering the 404 page needs the request, so that's the phase 2 decorator's job.
  - Found: `ObservingResourceService.py` has a third copy of the old rule, for telescope resources on the hidden legacy pages; left as is and filed as #91 (tech-debt). And `PhotometryService.GetAuthorizedHostPhotData_ByPhotometry` was broken (it filtered `HostPhotometry` on `photometry__id` and `HostPhotData` on `pk`, swapped) with no callers; removed (Dave). Checked on the production restore after migrating: Public reused, a non-superuser sees only the one TNS object and no photometry (fails closed), queries take about 0.01 s.
- **2026-11-17 (plan review 5, Dave, before phase 2):**
  - **One detail template, data filtered** instead of a separate TNS-object page: static facts about the object (the whole transient row, host, tags, aliases, links) are public once it exists. What's protected is time-varying data (photometry, spectra) and team metadata.
  - **Comments and follow-ups get their own groups now** (checkboxes, `Public` an option, pre-ticked with the author's data groups). Dave: part of this epic, found while designing. Existing ones go to `TSST` in the ETL step (review 11; first decided as `Public`).
  - Role vs data groups was first a `GroupInfo` model; dropped in review 6.
  - **Roles are native Django permissions** (`report_to_tns`, `resolve_on_tns`) instead of #52's hand-written group check, so superusers pass. This reverses #52 amendment 19.
  - **`can_edit`** is the one function deciding writes, with thin adapters.
  - Dave asked for framework-native designs by default (proposed for CLAUDE.md).
- **2026-11-17 (plan review 6, Dave):** No `GroupInfo`. With native permissions, a role is simply a group that grants permissions, so data groups are the groups without any (`data_groups()`). Permissions go on groups, as the Django docs recommend; giving them to users directly is for exceptions.
- **2026-11-17 (phase 2, part 1 build):** Phase 2 is built in four parts, each reviewed and committed: (1) the pages for one transient; (2) lists, dashboards, exports, and the endpoints by id; (3) the API and writes; (4) hiding the legacy pages, and the URL sweep.
  - **Part 1 built:**
    - `groups` on `Log` and `TransientFollowup`, and the `mutate_tns_metadata` permission (migrations 0018, 0019).
    - `data_groups()`, `can_edit()` and `authorized_logs()` in `TransientService`; `GetAuthorizedTransientDiffImages_ByUser` in `PhotometryService`.
    - `@transient_access` in `YSE_App/access.py`; the reworded 404 page.
    - `transient_detail` and `candidate_detail` (and `candidate_sed`), the candidate dashboard and helpers, the TNS form's photometry, and the three spectrum plots.
  - **Leaks found beyond the list of 18:** on the detail page, `transients_near_host` (names of hidden transients), `diff_images`, comments, follow-ups, and the `?bare=1` diagnostic; on the candidate page, the "next new candidate" link.
  - **Moved to part 2:**
    - The dashboard tables (`table_utils.py`): Last Mag, Last Obs. Date and Disc. Mag come from `Transient` model methods that query all photometry with no user, and sorting by them uses raw SQL over all photometry. They'll be replaced by per-user `Subquery`/`OuterRef` annotations.
    - `transient_summary`, which is a list view and runs the saved queries.
  - **Moved to part 3:** the `can_edit` template filter and the edit controls, with the server-side write checks; and serializer related fields, whose `queryset=X.objects.all()` lets a write point at a hidden transient. They'll get a field whose `get_queryset()` uses the services.
  - **Found:** none of the 36 views in `view_utils.py` has `@login_required`, and there's no login middleware, so anyone can fetch plots and finder charts by id. The three spectrum plots got it with the rule; the rest is proposed for part 2.
- **2026-11-17 (plan review 7, Dave):**
  - **One TNS permission,** `mutate_tns_metadata` ("Can mutate TNS metadata"), instead of two. Migrations 0018 and 0019 were rewritten in place: they weren't committed yet, and Dave rolled his local DB back first.
  - **`Public` is read-only for writes:** `can_edit` = superuser, or a member of one of the transient's non-`Public` groups. Staff status plays no part.
  - **Every endpoint needs a login** (a legacy mistake that it doesn't): `@login_required` on every view, plus `@transient_access` on views that take a transient (part 2). The URL sweep also requests every URL logged out and expects a login redirect or 401/403, with a short list of exceptions, each with a reason (login and logout, password reset, the static survey pages). Django 5.1's `LoginRequiredMiddleware` would be the native way, but we're on 4.0, and upgrading is a dependency change.
  - **API:** the default permission becomes `IsAuthenticated` (today `DjangoModelPermissionsOrAnonReadOnly` gives anonymous users read access), and the schema/docs view and API root get `AllowAny`. Anyone can see what the API offers; using it needs credentials (part 3).
- **2026-11-17 (phase 2, part 2, first half: dashboards, counts, search):**
  - **Photometry columns:** `PhotometryService.AnnotatePhotometrySummary(queryset, user)` gives each row `recent_mag`, `recent_magdate` and `disc_mag` as `Subquery`/`OuterRef` annotations over the photometry the user may see. The tables show and sort by them through two shared column helpers (`recent_mag_column`, `recent_magdate_column`), replacing:
    - the `Transient.recent_mag()`, `recent_magdate()` and `disc_mag()` methods, now deleted;
    - ten copies of the raw-SQL sort methods.
    The search filters' `annotate_with_disc_mag` became `annotate_search_fields`, which uses the view's annotation; a queryset without it fails loudly rather than searching all photometry. The other callers of the deleted methods (the legacy target-list downloads and `util/skycells.py`) were moved over, and the unused `dashboard_test.html` was deleted (Dave).
  - **Lists:** `table_utils.visible_rows()` / `visible_followup_rows()` narrow a table's rows to what the user may see and add the photometry summary. They're used by the main, archived and personal dashboards, search (by name and by coordinates), and the legacy YSE and follow-up tables. `get_transient_tags` uses `visible_transients`.
  - **Badges:** the sidebar's new-candidate and archived counts are per user (`simple_tag(takes_context=True)`).
  - **Saved queries:** all four places that run saved SQL (the personal dashboard, `transient_summary`, the bulk photometry download, `change_status_for_query`) go through `TransientService.filter_query_results`. It keeps only the names from the first column and narrows them to what the user may see; the plan said ids, but the existing convention is names.
  - **Left for part 4:** the YSE-only tables' `render_*` methods (follow-up resources and comments) and `yse_views.py`'s raw-SQL `recent_mag`, because their pages become superuser-only. `table_utils.dashboard_tables` (an early view putting every transient in one table) wasn't routed in `urls.py`: deleted with its template (Dave). Saved queries keep returning names, for consistency (Dave). Every test is tracked in `tests.md`, next to this plan.
- **2026-11-17 (phase 2, part 2b: exports, lookups, endpoints by id):**
  - **`@transient_access` guard mode** (`pass_transient=False`): it checks login and visibility, then calls the view unchanged. It also reads a positional id, because `salt2plot` calls `lightcurveplot_detail` directly. It's on every routed `view_utils` endpoint that takes a transient (light curves, SALT2, finder charts, PS1/HST/Chandra/Legacy images, airmass, rise/set, moon), and on the finder-chart methods through `method_decorator`. The other routed `view_utils` views got `@login_required`.
  - **Lookups and exports:** `get_transient`, the rising and new boxes, `box_search` and `get_host` read through `visible_transients` / `visible_hosts` / `filter_query_results`. The exports and `ztf_forced_phot` find their transient with `find_visible_transient`. `transient_summary` uses `visible_rows`, and its Last Mag / Last Obs. Date sorting uses the annotations instead of raw SQL.
  - **`query_api`:** only superusers get a saved query's raw rows. Everyone else gets the transients it names that they may see, in the box searches' name/RA/Dec/id shape. This also fixes its python-query branch, which crashed (`field_vals` was never set). Dave agreed. Its only callers are YSE-era scripts (the QUB and DECam ingests, which phase 3 removes from cron, and the `get_YSE_PAs` scripts, including three dead copies in `util/`); a script that needs raw rows runs as a superuser.
  - **Deleted as unused:** `get_all_transients_box` (no URL), and the `get_ps1_image` / `lightcurveplt` template filters with their own `get_all_phot_for_transient` (no template used them; they read transients and all photometry without the rule).
  - Tests are tracked in `tests.md`.
- **2026-11-17 (plan review 8, Dave, before part 3):**
  - **The rule set above.** Anyone who can see a transient may add comments, follow-up requests, photometry and spectra to it, tagged only with their own data groups or `Public`. Changing the transient itself needs `can_edit`. Items are changed or deleted by their author.
  - **Checked: the follow-up form doesn't enforce resource groups.** ToO and queued resources are shown by the old rule (the user's groups plus every ungrouped resource), classical ones without any filter. On submit, any resource and any transient is accepted, the transient's status is changed regardless of who asks, and the comment it creates gets no groups. All of this is fixed in part 3b.
- **2026-11-17 (plan review 9, Dave):**
  - **Role + scope:** curating needs the `curate_transients` permission ("Transient Curators") and membership in the transient's group. Read-only and curating are distinct, so a team can have many viewers and a few curators.
  - **Gate by the cost of a mistake.** Curating (status, tags, follow-ups, uploads) is reversible and audited. Choosing `Public` for data is publishing, so it's left to superusers (a "Release to Public" admin action), Resolve on TNS, and the #89 pipelines. Comments may be `Public`.
  - **A follow-up request is a real status change** (Dave corrected the #75 comment; edited there).
  - **Only superusers** change a transient's groups, delete, create users and assign groups.
  - **#91 (observing resources) is pulled in:** production has no resources, so there's nothing to migrate.
- **2026-11-17 (plan review 10, Dave):**
  - **Group access is set in the Django admin**, instead of a custom orphaned grid, a release page and hand-written ETL SQL: inlines on the transient's admin page for one transient, and a "Set group access" action on the filtered admin list for many (5b). TNS options stay separate from STZ-PZ group access.
  - **Groups are chosen per parent record** (`TransientPhotometry`, `TransientSpectrum`), not per point; only photometry and spectra are released, not comments or follow-ups.
  - **The single-transient page gets a `Public` warning label**, with no change in behaviour.
  - All 21 current users are TSST.
- **2026-11-17 (plan review 11, Dave):** The part 3 design is agreed and written up in "Part 3 design". Claude had started 3a before the go (the curator role, migration 0020, `can_edit` as role + scope, `can_comment`, `can_change`, and their tests, uncommitted); Dave asked to finish the design phase first, then give a go/no-go. Existing comments and follow-ups go to `Public` in the ETL step (or `TSST`: open); new ones always need groups.
- **2026-11-17 (part 3a build):** Found: `/api/users/` and `/api/groups/` returned every user's password hash, email, superuser flag and permissions to any logged-in user (`fields = "__all__"`). Filed as #92 and folded into part 3a (Dave): the risk starts only when external users get accounts, which can't happen before #86 ships. Behind STScI SSO, so no password resets. `HostCatalogViewSet` and `TagKindViewSet` had no permission class and were readable anonymously; the new default closes them.
- **2026-11-17 (part 3a build):**
  - **One rule, thin DRF adapters** (`YSE_App/access.py`):
    - `RulePermission` is the API's default: a login for everything, and writes by the view's `write_rule` (`curate` by default, `comment` for `Log`, `own` for per-user tables).
    - `ReadableQuerysetMixin` narrows every viewset through `TransientService.readable()`, one dispatcher that knows how each model reaches its transient or host.
    - `RuleRelatedField` narrows every link in a write through `TransientService.writable()`.
    - `GroupsField` takes groups by name, and only those the user may set (`settable_groups`); `set_groups()` keeps an item's other groups on update.
    - `IsSuperuser` covers `users` and `groups` (#92).
  - **Reference tables** (instruments, telescopes, bands, tags, statuses, ...) need the curator role to write, the same as everything else. They were writable by any logged-in user.
  - **Per-user tables** (profiles, saved-query links, telescopes to follow) list only the user's own rows. They listed everyone's.
  - **The photometry and spectra serializers' own group checks were replaced** by the shared field and helper, a fourth copy of the old rule. The point serializers used to save a point and only then check its parent (with "no group" meaning allowed); the parent is now checked before anything is saved.
  - **`groups` is shown and written by name** (e.g. `["TSST", "Public"]`), not as links to `group-detail`, which only superusers can open now. This changes the API for photometry and spectra, which used group links.
  - **On a transient, only a superuser changes `groups`.** On comments, follow-ups, photometry and spectra, at least one group is required now (the API part of phase 3's rule).
  - `auth_helpers.NotAuthorizedToAccessParent` stays for the resource serializers until #91 (3b).
- **2026-11-18 (plan review 12, Dave, while reviewing 3a):**
  - **The two-axis principle:** additive versus changing, by who sees the result. Uploads stay curator-only (data carries weight).
  - **Site-wide tables** (instruments, telescopes, bands, ...) are superuser-only to write: changing a JWST band is not curation. The TNS integrations may add missing ones.
  - **Tags and PIs:** anyone may create; only the creator changes; only superusers delete. Tagging a transient: anyone who can see it adds, a curator removes. Tag attribution and finer removal rules went to #75 as a comment.
  - **Obsolete YSE tables** are superuser-only, reads included.
  - **Tables not tied to a transient default to superuser-only writes,** so a new table fails closed.
- **2026-11-18 (review 12 applied to 3a):**
  - `RulePermission` takes the rule from the viewset's `write_rule`, or from its model: `curate` for rows tied to a transient or host, `site` (superusers) for everything else. Deleting is superuser-only.
  - Tags and PIs are `vocabulary`: anyone adds, the creator changes. The five obsolete YSE viewsets use `IsSuperuser`.
  - A `PATCH` that only adds tags to a transient needs only `can_add_tags` (can see it); the serializer refuses removing a tag without `can_edit`.
- **2026-11-18 (plan review 13, Dave, before 3b):**
  - **Deleting by reach** (above), replacing "deletes are superuser-only": curators delete what reaches only things they curate. The API follows the same rule as the app.
  - **Found while surveying 3b:** none of the 14 form views needed a login, and the two personal-dashboard remove views deleted anyone's pin or subscription by id; `ObservingResourceService` treated an ungrouped resource as everyone's; the follow-up form offered every classical resource; new resources got the hard-coded `YSE` group or none; comment emails went to everyone on `@channel` and to anyone mentioned. All fixed in 3b (11b).
  - **Filed:** #93 (comment notifications: audience and delivery, Slack preferred), #94 (audit deleting data, and a replace path for bad uploads; audit per record, never flood the database). #89 got the "button initiated, cron resolved" design.
  - Dave gave the go for 3b.
- **2026-11-18 (part 3b build):**
  - **The rule:** `TransientService` gained `can_curate` (the API's object check: transient, host or observing resource), `can_delete` (the review 13 table), `annotate_editable` (one `Exists` subquery per dashboard), `users_who_can_see`, `team_groups`, `own_data_groups`, and resources in `readable`/`writable`. `settable_groups` moved here from `access.py`; anonymous users may set none.
  - **Found and fixed: the API's DELETE was open to every staff user.** `ListCreateRetrieveUpdateDestroyViewSet` replaced the permission classes with DRF's `IsAdminUser` for `destroy`, which checks `is_staff` (20 of 21 users) and skipped `RulePermission`, so any staff login could delete a transient, instrument, band, telescope or tag. The override is gone; `RulePermission` → `can_delete` decides. 3a's tests missed it because their users weren't staff (`DeleteRuleTests` now uses one).
  - **API deletes:** only the viewsets that already offered DELETE (transients, tags, instruments, observatories, bands, telescopes) do; no new delete endpoint was added for data before #94 can audit it.
  - **Forms:** `forms.UserForm` builds each write form for its user and narrows its fields (transient, follow-up, resources, groups) with the rule; `access.UserFormMixin` (login + passing the user), `CuratorFormMixin` (`PermissionRequiredMixin` for resource forms) and `SuperuserRequiredMixin` (obsolete YSE forms) are the view side; `superuser_required` for function views.
  - **Resources (#91):** `ObservingResourceService` delegates to `TransientService.readable_resources`; the resource viewsets use `ReadableQuerysetMixin`; the serializers take `groups` by name (at least one, the writer's own) and copy their fields from one list, which also fixes the old ToO update that wrote `awarded_too_hours` into the trigger fields. `auth_helpers.py` is deleted. The observing and ToO calendars, night pages, target-list downloads, rise/set/moon endpoints and the automated spectrum request now see only the user's resources.
  - **Dashboards:** the 12 copies of the status dropdown are one `table_utils.status_column()`, shown only on rows annotated `editable`.
  - **Also:** the comment and follow-up forms require a transient (the model allows none).
- **2026-11-23 (part 4 build):**
  - **Legacy YSE pages:** the 33 routes decided in open question 1 (as revised) are wrapped in `superuser_required` in `urls.py`, so the hidden list is in one place and the legacy modules are untouched. Their raw-SQL magnitude columns now serve superusers only, who see everything anyway, so they weren't rewritten. The login page says to ask an administrator for an account (Dave).
  - **The URL sweeps** (`YSE_App/test_url_sweep.py`) build every named URL with `reverse()` from one table of argument values pointing at a secret group-A transient; a URL they can't build, or a page that fails on the fixture, fails the test until it gets a value or a listed reason. Outside connections are refused during the sweep.
  - **Found by the logged-out sweep, fixed:** **Explorer was open to anyone, logged out included**: `EXPLORER_PERMISSION_VIEW`/`CHANGE` were `lambda u: u`, but the argument is the request (django-sql-explorer 2.3), which is always truthy, so anyone could run raw SQL in the playground and save queries. Now `request.user.is_superuser` (brought forward from phase 4, row 8). Also: the legacy `submit_to_tns/<name>` had no login (superuser-only now, from row 7), and `download_target_list` / `download_targets_and_finders` had none (`@login_required`).
  - **Found by the logged-in sweep, fixed:** the observing-night, ToO-request and target-list pages crashed (`[0]` on an empty result) for a user with none of the resource; now a 404.
  - **No leak found** in the logged-in sweep; the 404 page and the box/cone searches echo what the user sent, which the sweep ignores.
  - **Bugs older than #86, fixed here (Dave: one-liners, and "handle normal/expected failure routes"):** `auth_login` redirected to an unchecked `next` (an open redirect; now `url_has_allowed_host_and_scheme`); `get_rising_transients/<ndays>` passed text to `timedelta` (broken for everyone); Django's `accounts/` URLs are cut down to `password_change` and its done page, which users need for their first password (its login page had no template, and password reset is moot under SSO); `query_api` `return`ed an unimported `Http404` and `download_bulk_photometry` crashed on an unknown name (both a 404 now); `/search/` without `q` shows no results instead of a 500. The upload endpoints answering a GET with a 500 is phase 3's (Dave).
  - **The Explorer-connection pages, checked on the production restore** (they can't run in the test database): 240 saved queries ran, 15 return rows for a superuser; for a non-superuser, `query_api` returned no transient outside their view and no raw columns. `box_search` returns only YSE-tagged transients of the last 90 days, so it's empty there by design.
