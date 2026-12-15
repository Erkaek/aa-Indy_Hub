# Indy Hub — Upgrade Notes

Follow the procedure for your installed version below.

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

For target version `1.19.0`, use the complete procedure
[above](#upgrading-from-1183-to-1190). Run it once after completing any
prerequisites for an older installed version below.

If a previous manual file merge left obsolete files in the installation, follow
[PROCESS_RESOLUTION_INSTALL.md](PROCESS_RESOLUTION_INSTALL.md).

## Choose your current version

For `1.18.3`, follow the procedure above. For an older version, complete its
additional prerequisites below, then follow that same procedure once.

| Current version   | Instructions                                              |
| ----------------- | --------------------------------------------------------- |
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

After restart, the new administration statistics are prepared automatically
and may take a few minutes to appear.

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
