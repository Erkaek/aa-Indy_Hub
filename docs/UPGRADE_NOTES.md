# Indy Hub — Upgrade Notes

Start with the instructions for [your installed version](#choose-your-current-version).
Versions before 1.19.0 have additional requirements, including database migrations.

## Upgrading from 1.19.1 to 1.19.2

**Planned for 1.19.2.** Indy Hub uses the OpenAPI paths supplied by django-esi
for rate limiting and diagnostics. Existing cooldowns continue to apply to
unchanged paths. Keep the current cache and ESI grants.

Material Exchange now matches any character currently linked to the member's
Alliance Auth account. A completed EVE contract with the wrong issuer, recipient
or amount requires review. Check the order notes and the original contract in EVE
before resolving discrepancies. Manual assignment requires a cached contract and
uses the same checks. Existing duplicate links are preserved for review. The
update does not rewrite past transactions or recalculate historical balances.

If an inventory refresh fails, the buy page keeps the last known quantities
and shows when stock was last synchronized. A price update alone no longer
changes that time. Check corporation asset access if prompted, or wait for
the indicated ESI retry delay. A complete inventory with no items in the
configured hangars still clears the corresponding stock.

These changes require no database migration, new dependency or settings change.
After installing the update, restart the web service, Celery workers and Beat
on the same version.

## Upgrading from 1.19.0 to 1.19.1

**User admin and local usage tracking are now disabled by default.** This also
applies if you previously enabled the optional usage middleware. Decide whether
to keep collecting local usage before restarting your installation.

- To keep **Settings → User admin**, add the following line to `local.py`
  (`conf/local.py` for Docker) on the web, worker and Beat services.

  ```python
  INDY_HUB_ANALYTICS = True
  ```

- To stop collection, omit the setting or use `INDY_HUB_ANALYTICS = False`.
  Only the Python boolean `True` enables it.

### Install 1.19.1

There are no new database migrations or dependency changes from 1.19.0.
Deploy the updated templates and static files together.

**Bare metal.** Activate the Alliance Auth virtual environment and run the
following commands from the directory containing `manage.py`.

```bash
python -m pip install --upgrade 'indy-hub==1.19.1'
python -m pip check
python manage.py collectstatic --noinput
```

**Docker.** Set `indy-hub==1.19.1` in `conf/requirements.txt`, rebuild the
Alliance Auth image and recreate the application containers. Run
`auth collectstatic --noinput` in the updated gunicorn container if your stack
does not collect static files automatically.

Restart the web service, all Celery workers and Celery Beat with the same
version and configuration. Beat reconciles the two reporting schedules on
startup. No manual schedule edits are needed.

### Check the result

- **Disabled** — Even superusers see no User admin link. Direct requests to
  `/indy_hub/settings/admin-users/` and its data, CSV and maintenance endpoints
  return 404. Indy Hub stops recording visits and updating account diagnostics
  and daily summaries. Queued rebuilds skip their work and the two manual
  rebuild commands report that analytics are disabled.

- **Enabled** — Open **Settings → User admin** as a superuser and load
  **Usage overview**. The console includes per-user activity, 30-day charts,
  account diagnostics, exports and maintenance actions. Existing users may
  show pending or outdated diagnostics until the daily refresh runs.
  To refresh immediately after enabling, run these optional commands in your
  Alliance Auth environment.

  ```bash
  python manage.py rebuild_admin_user_statuses
  python manage.py rebuild_indy_hub_usage_rollups
  ```

Turning the feature off leaves stored history intact. Re-enabling resumes
collection and uses retained history within the reporting window. Visits made
while disabled cannot be recovered. Industry sync, Material Exchange records
and Alliance Auth's native administration remain available as before.

In both modes, Indy Hub stops sending custom page, API and task events through
Alliance Auth analytics ([#203](https://github.com/Erkaek/aa-Indy_Hub/issues/203)).
The upgrade leaves any messages already queued by older versions alone.
Alliance Auth's own reporting settings still control its native installation
statistics, including whether the extension is reported as installed.

### Darkly and Flatly themes

The [contrast fixes](https://github.com/Erkaek/aa-Indy_Hub/issues/200) follow
the theme selected in Alliance Auth. No theme setting or database change is
required.

- In Darkly, check the Craft Planner loading steps, blueprint search and **Buy**
  totals, along with closed orders in **Material Exchange**.
- In Flatly, check that selected materials remain readable in **Material Exchange**
  configuration.
- If a copy request allows both personal and corporate blueprints, open the
  source selector and choose **Cancel** to verify it closes without sending an offer.
- On mobile, check that the structure registry fits the screen and closed orders
  show the status and date without horizontal scrolling.

## Upgrading from 1.18.3 to 1.19.0

Requires Alliance Auth 5, Python 3.12+, Django 5.2.20 or newer in the 5.2 series,
django-esi 10.2+ and django-eveonline-sde 2.
The install command below updates Python dependencies.

1. Back up the Alliance Auth database and stop Celery Beat and workers.
   Pause Material Exchange submissions during the upgrade. Migration
   `0120_material_exchange_price_precision` widens the unit and line prices on
   buy orders, sell orders and transactions to six decimal places. Allow time
   for table alterations on large installations. Existing amounts are preserved.
   Reversing this migration can round new amounts, so keep the backup.

1. Activate the Alliance Auth virtual environment and open the directory
   containing `manage.py`.

1. Use a prefork worker to enforce Indy Hub's task time limits. An existing
   shared prefork worker is sufficient. If your workers must remain on threads,
   use the [dedicated worker setup](deployment/README.md#worker-configuration).

1. If django-eveonline-sde 2.x is not already installed with its SDE data loaded,
   follow its [official installation instructions](https://github.com/Solar-Helix-Independent-Transport/django-eveonline-sde#setup)
   before continuing.

1. Run these commands. Stop if a command fails:

   ```bash
   python -m pip install --upgrade 'indy-hub==1.19.0'
   python -m pip check
   python manage.py migrate
   python manage.py collectstatic --noinput
   ```

1. Restart gunicorn, Celery Beat and all Celery workers.

1. Open Indy Hub and check that your pages and projects load normally.
   The automatic SDE check is scheduled every ten minutes; industry calculations
   become available once it succeeds.

For Docker, set `indy-hub==1.19.0` in `conf/requirements.txt` and rebuild your
Alliance Auth image instead of running `pip install` inside a container. Run the
same Django commands in your gunicorn container (`auth` may replace
`python manage.py`), then start/recreate the application containers with the new
image. Keep Beat and workers stopped until the Django commands have completed.

### If industry calculations remain unavailable

Run this diagnostic in the Alliance Auth environment:

```bash
python manage.py check_industry_rules --status
```

See [industry compatibility troubleshooting](INDUSTRY_RULES.md#automatic-global-compatibility-check)
for the reported error. The compatibility check normally runs automatically;
there is no recurring manual qualification step.

For changes in this release, see the [changelog](../CHANGELOG.md#1190---2026-12-15).

## Standard upgrade

From 1.19.1, see the [planned 1.19.2 update](#upgrading-from-1191-to-1192).

From 1.19.0, use the [1.19.1 instructions](#upgrading-from-1190-to-1191).

From 1.18.3 or earlier, complete any prerequisites for your installed version.
Follow the [1.19.0 upgrade procedure](#upgrading-from-1183-to-1190), including
the backup, worker, SDE and migration steps. For a direct upgrade to 1.19.1,
use `indy-hub==1.19.1` in the install command or Docker requirements and
[choose your local analytics setting](#upgrading-from-1190-to-1191) before
restarting. Run the migration and static file commands once.

If a previous manual file merge left obsolete files in the installation, follow
[PROCESS_RESOLUTION_INSTALL.md](PROCESS_RESOLUTION_INSTALL.md).

## Choose your current version

For 1.18.3 or earlier, review the [standard upgrade](#standard-upgrade)
alongside the prerequisites for your installed version.

| Current version   | Instructions                                              |
| ----------------- | --------------------------------------------------------- |
| `1.19.1`          | [Upgrade from 1.19.1](#upgrading-from-1191-to-1192)       |
| `1.19.0`          | [Upgrade from 1.19.0](#upgrading-from-1190-to-1191)       |
| `1.18.3`          | [Upgrade from 1.18.3](#upgrading-from-1183-to-1190)       |
| `1.18.2`          | [Upgrade from 1.18.2](#upgrade-from-1182)                 |
| `1.17.x`          | [Upgrade from 1.17.x](#upgrade-from-117x)                 |
| `1.16.x`          | [Upgrade from 1.16.x](#upgrade-from-116x)                 |
| `1.15.x`          | [Upgrade from 1.15.x](#upgrade-from-115x)                 |
| `1.14.x`          | [Upgrade from 1.14.x](#upgrade-from-114x)                 |
| `1.13.x`          | [Upgrade from 1.13.x](#upgrade-from-113x)                 |
| `1.12.x`          | [Upgrade from 1.12.x](#upgrade-from-112x)                 |
| `1.11.x`          | [Upgrade from 1.11.x](#upgrade-from-111x)                 |
| `1.10.x`          | [Upgrade from 1.10.x](#upgrade-from-110x)                 |
| `1.9.x` and older | [Upgrade from 1.9.x or older](#upgrade-from-19x-or-older) |

## Upgrade from 1.18.2

There are no extra commands. Run the standard upgrade.

From 1.19.1 onward, [opt in to local analytics](#upgrading-from-1190-to-1191)
to keep the administration statistics. Preparation can take a few minutes.

Personal crafting projects continue to use personal blueprints only. If you
want users to be able to choose authorized corporation blueprints as a fallback,
add this optional setting to `local.py`:

```python
INDY_HUB_PERSONAL_PROJECTS_ALLOW_CORP_BP = True
```

Material Exchange administrators can now set a fixed member-sale price for an
exact item when its Jita market data is incomplete. This is available directly
in `Material Exchange → Settings`; no server setting is needed.

The Structure Registry now explains which activities to review when an NPC
Station is added or edited. Existing saved activities are not changed.

## Upgrade from 1.17.x

Before upgrading:

- Remove any automation that runs `sync_sde_compat` or `indy_sde_compat`; these
  commands are no longer used.
- If another Alliance Auth service already forwards notifications to Discord,
  set `INDY_HUB_NOTIFICATION_DISPATCH_MODE = "aa_only"` in `local.py` to avoid
  duplicate messages.

Then run the standard upgrade. Existing users do not need to re-link characters
for the removed online-location scope.

## Upgrade from 1.16.x

Before running `migrate`, stop Celery Beat and Celery workers. Keep them stopped
until the standard upgrade is complete, then restart all Alliance Auth services.

Optional: if users work with very large catalogues or crafting projects, review
`INDY_HUB_MAX_FORM_FIELDS` and `INDY_HUB_MAX_REQUEST_BODY_BYTES` in `local.py`.

## Upgrade from 1.15.x

Before upgrading:

- Back up the database.
- Stop Celery Beat and Celery workers until the upgrade is complete.

After upgrading:

- Update legacy simulation bookmarks to the project list. Compatibility routes
  still redirect there; they do not restore the retired editor.
- Review the three current [Indy Hub permissions](../README.md#permissions)
  in Alliance Auth; there are no separate Structure/Crafting permission codenames.

## Upgrade from 1.14.x

Before upgrading:

- Back up the database.

- Install the current SDE backend:

  ```bash
  pip install django-eveonline-sde
  ```

- Stop Celery Beat and Celery workers until the upgrade is complete.

After upgrading:

- Update bookmarks that still use old `simulation*` pages.
- Review the three current [Indy Hub permissions](../README.md#permissions)
  in Alliance Auth; there are no separate Structure/Crafting permission codenames.
- Optionally uninstall `django-eveuniverse` after confirming that no other
  Alliance Auth application uses it.

## Upgrade from 1.13.x

Before upgrading:

- Back up the database.

- If you use direct Discord messages, install one supported provider:

  ```bash
  pip install "indy-hub[aadiscordbot]"
  # or
  pip install "indy-hub[discordnotify]"
  ```

- Install the current SDE backend:

  ```bash
  pip install django-eveonline-sde
  ```

- Stop Celery Beat and Celery workers until the upgrade is complete.

After upgrading:

- Enable Material Exchange in `Material Exchange → Settings` if you use it.
- Ask corporation directors using Material Exchange to re-link their corporation
  tokens for the division and corporation-contract scopes.
- Update bookmarks that still use old `simulation*` pages.
- Review the three current [Indy Hub permissions](../README.md#permissions)
  in Alliance Auth; there are no separate Structure/Crafting permission codenames.
- Optionally configure Discord notification webhooks in
  `Django Admin → Indy Hub → Notification Webhooks`.

## Upgrade from 1.12.x

Follow all steps in [Upgrade from 1.13.x](#upgrade-from-113x).

Before upgrading, also notify Material Exchange users that contract titles must
contain the order reference, for example `INDY-123`. Existing open contracts
without a reference should be closed or corrected.

## Upgrade from 1.11.x

Follow all steps in [Upgrade from 1.12.x](#upgrade-from-112x). There are no
additional steps specific to 1.11.x.

## Upgrade from 1.10.x

Follow all steps in [Upgrade from 1.12.x](#upgrade-from-112x).

After upgrading, also:

- Assign the corporation asset and blueprint-copy management permissions to the
  appropriate groups in Django Admin.
- Ask corporation directors to re-link their tokens so Indy Hub can validate
  corporation roles and Material Exchange access.
- Optionally configure corporation token allow-lists in Token Management.

## Upgrade from 1.9.x or older

Follow all steps in [Upgrade from 1.10.x](#upgrade-from-110x). The standard
service restart also reloads all current background schedules; no separate
schedule repair is required.

## After the upgrade

Check that:

- the Indy Hub pages open normally;
- gunicorn, Celery Beat, and Celery workers are running;
- Material Exchange is enabled if your installation uses it;
- the expected groups still have access to Industry Structures and Crafting
  Projects.

For a user-facing summary of changes, see [CHANGELOG.md](../CHANGELOG.md).
