"""Add the CSV form of a dataset's JSON distribution and put it first.

A dataset whose rows live in a file references that file through a
distribution. A JSON distribution carries one object per row, so reading it
means building a model per cell; the CSV form carries the pint-pandas
``(field, unit)`` header and reads as a frame in the time pandas needs. The
dashboard reads the first distribution it can parse, so the CSV one is
inserted at the front.

The JSON distribution is kept, and so is its file: nothing is deleted, and
reverting means dropping the first entry again. Remove it once the dashboard
has confirmed the CSV.

Idempotent: a dataset that already has a ``text/csv`` distribution is skipped.
A distribution without ``media_type`` is read as JSON when its URL ends in
``.json``, which is the shape the earlier upload scripts wrote.

Run the dry run first::

    python migrate_dataset_distributions_to_csv.py
    python migrate_dataset_distributions_to_csv.py --execute
"""

import sys
import uuid
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from migration_base import run_migration
from opensemantic.base import _pint_csv
from opensemantic.base._dataset_controller_mixin import (
    _file_url,
    _frame_from_entries,
    _json_entries,
    _NamedBytesIO,
    row_class_of,
)

DEFAULT_CATEGORIES = ["Category:OSWfe72974590fd4e8ba94cd4e8366375e8"]  # Dataset
DEFAULT_COMMENT = "Add the CSV distribution of the dataset rows"

CSV_MEDIA_TYPE = "text/csv"
JSON_MEDIA_TYPE = "application/json"

# Fixed namespace for the UUIDs of the CSV file pages, so a rerun writes the
# same page instead of a second one. Never change it.
FILE_NAMESPACE = uuid.UUID("6c6dd3ff-1a2d-5f73-9a4f-0b0d3b0a1f55")


def _is_json(distribution: dict) -> bool:
    """Whether a distribution entry points at the JSON form of the rows."""
    media_type = distribution.get("media_type")
    if media_type:
        return media_type == JSON_MEDIA_TYPE
    url = distribution.get("download_url") or distribution.get("access_url") or ""
    return url.endswith(".json")


def _file_title(distribution: dict) -> Optional[str]:
    """The ``OSW....json`` file name a distribution's URL names."""
    url = distribution.get("download_url") or distribution.get("access_url") or ""
    if "File:" not in url:
        return None
    return url.rsplit("File:", 1)[1]


def _dataset_class(type_iri: str) -> Optional[type]:
    """The model class registered for a category IRI, v1 before v2.

    The cycling classes are v1, and that is the layer whose row models carry
    the units this reads.
    """
    import opensemantic.batteries  # noqa: F401 - registers the types
    import opensemantic.batteries.v1  # noqa: F401
    from oold.model import _types as v2_types
    from oold.model.v1 import _types as v1_types

    return v1_types.get(type_iri) or v2_types.get(type_iri)


def _read_frame(wtsite: Any, file_title: str, row_cls: type):
    """The rows of a wiki JSON file as a pint-pandas frame."""
    from osw.controller.file.wiki import WikiFileController
    from osw.core import OSW

    # name as well as title: the controller derives the suffix from the name
    # and raises on None
    controller = WikiFileController(
        osw=OSW(site=wtsite), title=file_title, name=file_title
    )
    with controller.get() as handle:
        payload = handle.read()
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return _frame_from_entries(row_cls, _json_entries(payload))


def _upload_csv(wtsite: Any, name: str, label: list, payload: bytes):
    """Write ``payload`` to a wiki file page.

    Returns its download URL and its full page title, the pair that
    ``externalize_data`` records, so the entry is the same shape as one it
    writes and the dashboard reads the file through the wiki controller
    rather than fetching the URL unauthenticated.
    """
    from osw.controller.file.wiki import WikiFileController
    from osw.core import OSW, model

    osw_obj = OSW(site=wtsite)
    controller = WikiFileController(
        uuid=uuid.uuid5(FILE_NAMESPACE, f"csv:{name}"),
        label=label or [model.Label(text=name)],
        name=name,
        osw=osw_obj,
    )
    controller.put(_NamedBytesIO(payload, name))
    osw_obj.store_entity(
        OSW.StoreEntityParam(
            entities=[controller.cast(model.WikiFile)],
            overwrite=True,
            namespace=controller.namespace,
        )
    )
    return _file_url(controller), f"{controller.namespace}:{controller.title}"


def migrate_page(page, page_title, *, dryrun=True, wtsite=None) -> bool:
    jsondata = page.get_slot_content("jsondata")
    if not isinstance(jsondata, dict):
        return False
    distributions = jsondata.get("distributions") or []
    if not distributions:
        return False
    if any(d.get("media_type") == CSV_MEDIA_TYPE for d in distributions):
        return False

    source = next((d for d in distributions if _is_json(d)), None)
    if source is None:
        return False
    file_title = _file_title(source)
    if file_title is None:
        print("  JSON distribution names no wiki file, skipped")
        return False

    type_iri = (jsondata.get("type") or [None])[0]
    dataset_cls = _dataset_class(type_iri) if type_iri else None
    row_cls = row_class_of(dataset_cls) if dataset_cls else None
    if row_cls is None:
        print(f"  no row model for {type_iri}, skipped")
        return False

    print(f"  reading File:{file_title} as {row_cls.__name__}")
    frame = _read_frame(wtsite, file_title, row_cls)
    payload = _pint_csv.to_csv(frame)
    name = file_title.rsplit(".", 1)[0] + ".csv"
    print(f"  {len(frame)} rows -> {name} ({len(payload)} bytes)")

    if dryrun:
        return True

    url, file_page = _upload_csv(wtsite, name, jsondata.get("label"), payload)
    distributions.insert(
        0,
        {
            "media_type": CSV_MEDIA_TYPE,
            "byte_size": len(payload),
            "download_url": url,
            "file": file_page,
        },
    )
    jsondata["distributions"] = distributions
    page.set_slot_content("jsondata", jsondata)
    return True


if __name__ == "__main__":
    sys.exit(
        run_migration(
            description=__doc__.split("\n")[0],
            default_categories=DEFAULT_CATEGORIES,
            default_comment=DEFAULT_COMMENT,
            migrate_page=migrate_page,
        )
    )
