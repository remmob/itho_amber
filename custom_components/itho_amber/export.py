"""Export the heat pump settings to a CSV file.

The export lists every setting the integration exposes (numbers, selects,
switches and the read-only setting sensors below the realtime block), plus the
software versions and the current working mode from the realtime block. Values
are written the way Home Assistant shows them, so a select gives its option
text and a switch on/off.

The file is stored under /config/itho_amber_export and offered through an
authenticated download view. The link in the notification is signed and
expires, so nothing ends up in /config/www where it would be public.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from datetime import timedelta
from pathlib import Path

from aiohttp import web

from homeassistant.components import persistent_notification
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.http import KEY_HASS
import homeassistant.util.dt as dt_util

from .const import ATTR_SW_VERSION, DOMAIN

_LOGGER = logging.getLogger(__name__)

EXPORT_FOLDER = f"{DOMAIN}_export"
DOWNLOAD_URL = f"/api/{DOMAIN}/export"
LINK_VALID_FOR = timedelta(hours=1)
DATA_VIEW_REGISTERED = f"{DOMAIN}_export_view_registered"

# Only names this module writes itself can be downloaded.
FILENAME_RE = re.compile(r"^amber_[0-9]{8}_[0-9]{6}\.csv$")

# Sensors from register 499 up are realtime values. Of those only the working
# mode and the software versions belong in a settings export.
REALTIME_START = 499
REALTIME_INCLUDED = {"499", "501", "502", "503", "504"}

# Settings that are not tied to a single register.
EXTRA_SENSORS = {"legionella_schedule"}

SWITCH_TEXT = {
    "nl": {STATE_ON: "aan", STATE_OFF: "uit"},
}


def _sort_key(register: str):
    """Numeric registers first in order, named ones after them."""
    return (0, int(register), "") if register.isdigit() else (1, 0, register)


def _include(domain: str, register: str) -> bool:
    """Decide whether an entity belongs in the export."""
    if domain in ("number", "select", "switch"):
        return True
    if domain != "sensor":
        return False
    if register in EXTRA_SENSORS:
        return True
    if not register.isdigit():
        # Alarms (P01, F01, ...), delta-T, connection status and method.
        return False
    if int(register) < REALTIME_START:
        return True
    return register in REALTIME_INCLUDED


def _display_value(hass: HomeAssistant, domain: str, state) -> str:
    """Return the value as Home Assistant shows it."""
    if state is None:
        return ""
    value = state.state
    language = hass.config.language.split("-")[0]

    if domain == "switch":
        return SWITCH_TEXT.get(language, {}).get(value, value)

    if domain in ("number", "sensor") and language == "nl":
        # Dutch shows a decimal comma; Excel in Dutch expects one too.
        try:
            float(value)
        except ValueError:
            return value
        return value.replace(".", ",")

    return value


def _build_rows(hass: HomeAssistant, hub_name: str) -> list[list[str]]:
    """Collect the rows for one heat pump from the entity registry."""
    registry = er.async_get(hass)
    prefix = f"{hub_name}_"
    rows = []

    for entry in list(registry.entities.values()):
        if entry.platform != DOMAIN or not entry.unique_id.startswith(prefix):
            continue
        register = entry.unique_id[len(prefix):]
        if not _include(entry.domain, register):
            continue

        state = hass.states.get(entry.entity_id)
        # The entity's own name, without the device name and the hub name in
        # front of it; a name the user set in the UI wins.
        name = entry.name or entry.original_name or entry.entity_id
        if name.startswith(f"{hub_name} "):
            name = name[len(hub_name) + 1:]
        unit = (state.attributes.get("unit_of_measurement") if state else None) or ""
        value = _display_value(hass, entry.domain, state)
        if entry.disabled_by is not None:
            value = "disabled"

        rows.append([register, entry.entity_id, name, value, unit])

    rows.sort(key=lambda row: (_sort_key(row[0]), row[1]))
    return rows


def _write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so Excel reads the degree sign and Δ correctly.
    path.write_text(content, encoding="utf-8-sig", newline="")


async def async_export_csv(hass: HomeAssistant, hub_name: str) -> str:
    """Write the export file and post a notification with a download link.

    Returns the file name.
    """
    now = dt_util.now()
    filename = f"amber_{now.strftime('%Y%m%d_%H%M%S')}.csv"
    rows = _build_rows(hass, hub_name)

    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow([f"Itho Amber export {now.strftime('%Y-%m-%d %H:%M:%S')}", f"integration {ATTR_SW_VERSION}"])
    writer.writerow(["register", "entity_id", "name", "value", "unit"])
    writer.writerows(rows)

    path = Path(hass.config.path(EXPORT_FOLDER)) / filename
    await hass.async_add_executor_job(_write_file, path, buffer.getvalue())
    _LOGGER.info("Exported %d entities to %s", len(rows), path)

    url = async_sign_path(hass, f"{DOWNLOAD_URL}/{filename}", LINK_VALID_FOR)
    persistent_notification.async_create(
        hass,
        title="Itho Amber export",
        message=(
            f"{len(rows)} entities exported to `{EXPORT_FOLDER}/{filename}`.\n\n"
            # A plain markdown link is handled inside the Home Assistant app
            # and never reaches the download view; target opens a new window.
            f'<a href="{url}" target="_blank" rel="noopener">Download {filename}</a>\n\n'
            f"The link is valid for {int(LINK_VALID_FOR.total_seconds() // 3600)} hour."
        ),
        notification_id=f"{DOMAIN}_export",
    )
    return filename


class AmberExportView(HomeAssistantView):
    """Serve an export file to a signed-in user or a signed link."""

    url = DOWNLOAD_URL + "/{filename}"
    name = f"api:{DOMAIN}:export"
    requires_auth = True

    async def get(self, request: web.Request, filename: str) -> web.StreamResponse:
        if not FILENAME_RE.match(filename):
            return web.Response(status=404)
        hass = request.app[KEY_HASS]
        path = Path(hass.config.path(EXPORT_FOLDER)) / filename
        if not await hass.async_add_executor_job(path.is_file):
            return web.Response(status=404)
        return web.FileResponse(
            path,
            headers={
                "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )


def async_register_export_view(hass: HomeAssistant) -> None:
    """Register the download view once per Home Assistant run."""
    if hass.data.get(DATA_VIEW_REGISTERED):
        return
    hass.http.register_view(AmberExportView())
    hass.data[DATA_VIEW_REGISTERED] = True
