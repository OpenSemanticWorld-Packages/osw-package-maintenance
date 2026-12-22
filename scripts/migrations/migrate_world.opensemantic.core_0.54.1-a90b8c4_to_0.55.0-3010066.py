"""Move Category schemas to the definitions section layout of core 0.55.0.

Source: world.opensemantic.core v0.54.1 (commit a90b8c4, 2026-03-20)
Target: world.opensemantic.core v0.55.0 (commit 3010066, 2026-03-20)

In v0.55.0 Category:Category inherits from CharacteristicType
(Category:OSWffe74f291d354037b318c422591c5023) instead of Category:Entity. The
form editor therefore generates the schema of every Category page into
$defs/generated instead of the root. A page saved before v0.55.0 still holds
the output of the Category:Category template at its root, and the root wins
over $defs/generated, so these members shadow the generated ones once the page
is regenerated.

Changes to the jsonschema slot of every page in the Category namespace:
  - a page without $defs/generated is regenerated like a save in the form
    editor (templates of the schemas of jsondata.type along their allOf chain)
  - root members that the Category:Category template wrote and that
    $defs/generated now defines are removed: uuid, type, x-oold-version,
    properties.type.default, the required entries that $defs/generated also
    requires, and root allOf refs that $defs/generated repeats
  - "default": [""] of the properties tool, input and output is removed: the
    ProcessType template (Category:OSWc11438cd6c814ed1a5a253555ee351b4) wrote
    it for an empty default before world.opensemantic.base v0.43.1, and the
    current template no longer writes it
  - every other root member is kept, because the root holds the hand-written
    schema and overrides the generated one, also partially. A root property
    that $defs/generated also defines is reported and needs a decision per
    page: a stale definition from before the switch, or a deliberate override
    (https://github.com/OpenSemanticLab/mediawiki-extensions-OpenSemanticLab/issues/60)

A page that already has $defs/generated is not regenerated. Its @context can
still have the generated block after a hand-written one, and regenerating it
would empty the hand-written block
(https://github.com/OpenSemanticLab/mediawiki-extensions-OpenSemanticLab/issues/57).

Pages are listed from the page table, not via SMW, so none is missed.

Requires osw-python with strip_root_identity_members
(https://github.com/OpenSemanticLab/osw-python/pull/251) and with list
rendering like Handlebars.js
(https://github.com/OpenSemanticLab/osw-python/pull/252). Without the latter a
list-valued range is written as its Python repr. A page whose root allOf holds
an inline schema needs oold with https://github.com/OO-LD/oold-python/pull/189.

A page whose template does not render valid JSON is reported as an error and
not written. The form editor cannot save such a page either.

Usage:
    # Dry-run (default)
    python scripts/migrations/migrate_world.opensemantic.core_0.54.1-a90b8c4_to_0.55.0-3010066.py

    # Execute
    python scripts/migrations/migrate_world.opensemantic.core_0.54.1-a90b8c4_to_0.55.0-3010066.py --execute

    # Target a specific wiki
    python scripts/migrations/migrate_world.opensemantic.core_0.54.1-a90b8c4_to_0.55.0-3010066.py -d <domain> --cred-file path/to/accounts.pwd.yaml
"""

import copy
import json
import sys
from typing import Dict, List, Optional, Tuple

from migration_base import run_migration
from osw.core import (
    CHARACTERISTIC_TYPE_TITLE,
    SCHEMA_DEF_KEY,
    SCHEMA_GEN_DEF_KEY,
    collect_category_template_titles,
    merge_generated_jsonld_context,
    remove_generated_schema_section,
    reset_generated_jsonld_context,
    strip_root_identity_members,
)
from osw.utils.oold import (
    AggregateGeneratedSchemasParam,
    AggregateGeneratedSchemasParamMode,
    aggregate_generated_schemas,
    escape_json_strings,
)
from osw.utils.templates import (
    compile_handlebars_template,
    eval_compiled_handlebars_template,
)
from osw.wtsite import WtPage, WtSite

DEFAULT_CATEGORIES: List[str] = []

DEFAULT_COMMENT = (
    "Move the generated schema to $defs/generated (core v0.54.1 -> v0.55.0)"
)

# members the Category:Category template wrote to the root before v0.55.0, other
# than the ones the generation writes to the root on purpose (title, description)
CATEGORY_TEMPLATE_ROOT_MEMBERS = ("type", "x-oold-version")
# properties for which the ProcessType template wrote "default": [""]
PROCESS_TYPE_PROPERTIES = ("tool", "input", "output")


def list_category_pages(wtsite: WtSite) -> List[str]:
    """Titles of all pages in the Category namespace, from the page table."""
    return [p.name for p in wtsite.mw_site.allpages(namespace=14)]


class _TemplateCache:
    """Compiled schema templates and template lists, shared by all pages."""

    def __init__(self, wtsite: WtSite):
        self.wtsite = wtsite
        self.pages: Dict[str, object] = {}
        self.templates: Dict[str, object] = {}
        self.titles: Dict[Tuple[str, ...], List[str]] = {}

    def get_pages(self, titles: List[str]) -> list:
        missing = [t for t in titles if t not in self.pages]
        if missing:
            for page in self.wtsite.get_page(
                WtSite.GetPageParam(titles=missing)
            ).pages:
                self.pages[page.title] = page
        return [self.pages[t] for t in titles if t in self.pages]

    def template_titles(self, meta_categories: List[str]) -> List[str]:
        key = tuple(meta_categories)
        if key not in self.titles:
            self.titles[key] = collect_category_template_titles(
                self.get_pages, meta_categories
            )
        return self.titles[key]

    def template(self, title: str):
        if title not in self.templates:
            (page,) = self.get_pages([title]) or [None]
            text = page.get_slot_content("schema_template") if page else None
            self.templates[title] = compile_handlebars_template(text) if text else None
        return self.templates[title]


_cache: Optional[_TemplateCache] = None


def regenerate(
    cache: _TemplateCache, page_title: str, jsondata: dict, stored: dict
) -> dict:
    """The jsonschema slot as the form editor writes it on save.

    Mirrors the schema generation of OSW.store_entity(), which reproduces the
    form editor. Raises when a template does not render valid JSON, so that
    nothing is written for an incomplete generation.
    """
    meta_categories = jsondata.get("type") or ["Category:Category"]
    if isinstance(meta_categories, str):
        meta_categories = [meta_categories]
    template_titles = cache.template_titles(meta_categories)
    definitions = CHARACTERISTIC_TYPE_TITLE in template_titles

    generated_schemas = {}
    for title in template_titles:
        template = cache.template(title)
        if template is None:
            continue
        schema_str = eval_compiled_handlebars_template(
            template,
            escape_json_strings(copy.deepcopy(jsondata)),
            {"_page_title": page_title, "_current_subject_": page_title},
        )
        generated_schemas[title] = json.loads(schema_str)
    if not generated_schemas:
        raise ValueError("no schema template produced a schema")

    schema = copy.deepcopy(stored)
    had_generated_section = (
        isinstance(schema.get(SCHEMA_DEF_KEY), dict)
        and SCHEMA_GEN_DEF_KEY in schema[SCHEMA_DEF_KEY]
    )
    if definitions:
        reset_generated_jsonld_context(schema, had_generated_section)
    remove_generated_schema_section(schema, SCHEMA_DEF_KEY, SCHEMA_GEN_DEF_KEY)
    if definitions:
        for generated_schema in generated_schemas.values():
            if "@context" in generated_schema:
                merge_generated_jsonld_context(
                    schema, generated_schema.pop("@context")
                )
    mode = (
        AggregateGeneratedSchemasParamMode.DEFINITIONS_SECTION
        if definitions
        else AggregateGeneratedSchemasParamMode.ROOT_LEVEL
    )
    return aggregate_generated_schemas(
        AggregateGeneratedSchemasParam(
            target_schema=schema,
            generated_schemas=generated_schemas,
            mode=mode,
            def_key=SCHEMA_DEF_KEY,
            gen_def_key=SCHEMA_GEN_DEF_KEY,
        )
    ).aggregated_schema


def remove_category_template_residue(schema: dict, generated: dict) -> List[str]:
    """Removes the root members the Category:Category template wrote before
    v0.55.0 where the generated section defines them. Returns what was removed."""
    def type_def(s):
        type_def = (s.get("properties") or {}).get("type")
        return type_def if isinstance(type_def, dict) else {}

    removed = []
    before = copy.deepcopy(schema)
    strip_root_identity_members(schema, generated)
    if "uuid" in before and "uuid" not in schema:
        removed.append("uuid")
    if "default" in type_def(before) and "default" not in type_def(schema):
        removed.append("properties.type.default")
    if len(before.get("allOf") or []) != len(schema.get("allOf") or []):
        removed.append("allOf refs repeated by the generated section")
    for key in CATEGORY_TEMPLATE_ROOT_MEMBERS:
        if key in schema and key in generated and schema[key] == generated[key]:
            del schema[key]
            removed.append(key)
    root_required = schema.get("required")
    generated_required = generated.get("required")
    if isinstance(root_required, list) and isinstance(generated_required, list):
        kept = [r for r in root_required if r not in generated_required]
        if len(kept) != len(root_required):
            removed.append(
                "required "
                + ", ".join(r for r in root_required if r in generated_required)
            )
            if kept:
                schema["required"] = kept
            else:
                del schema["required"]
    root_props = schema.get("properties") or {}
    for name in PROCESS_TYPE_PROPERTIES:
        definition = root_props.get(name)
        if isinstance(definition, dict) and definition.get("default") == [""]:
            del definition["default"]
            removed.append(f'properties.{name}.default [""]')
            if not definition:
                del root_props[name]
    return removed


def _leaves(value, path=""):
    if isinstance(value, dict) and value:
        for key, item in value.items():
            yield from _leaves(item, f"{path}.{key}" if path else key)
    else:
        yield path, value


def property_overrides(schema: dict, generated: dict) -> List[str]:
    """Root property leaves that set a generated leaf to another value.

    The readers merge the root deeply over the generated section, so only a
    leaf that both define with different values overrides. A leaf that only
    the root sets, e.g. options, is a hand-written addition and needs no
    decision."""
    overrides = []
    root_props = schema.get("properties") or {}
    generated_props = generated.get("properties") or {}
    for name, root_def in root_props.items():
        if name not in generated_props:
            continue
        generated_leaves = dict(_leaves(generated_props[name]))
        differing = [
            path
            for path, value in _leaves(root_def)
            if path in generated_leaves and generated_leaves[path] != value
        ]
        if differing:
            overrides.append(f"{name}: root overrides {', '.join(differing)}")
    return overrides


def migrate_page(page: WtPage, page_title: str, wtsite: WtSite) -> bool:
    """Regenerate a root-level page and remove the template residue at root.

    Returns True if the page was modified.
    """
    global _cache
    if _cache is None or _cache.wtsite is not wtsite:
        _cache = _TemplateCache(wtsite)

    jd = page.get_slot_content("jsondata")
    if not isinstance(jd, dict):
        print("  skipped (jsondata is not a dict)")
        return False
    stored = page.get_slot_content("jsonschema")
    if not isinstance(stored, dict):
        print("  skipped (jsonschema is not a dict)")
        return False

    generated = (stored.get(SCHEMA_DEF_KEY) or {}).get(SCHEMA_GEN_DEF_KEY)
    if isinstance(generated, dict):
        schema = copy.deepcopy(stored)
    else:
        schema = regenerate(_cache, page_title, jd, stored)
        generated = (schema.get(SCHEMA_DEF_KEY) or {}).get(SCHEMA_GEN_DEF_KEY)
        if not isinstance(generated, dict):
            print("  skipped (stays in root level mode, no CharacteristicType)")
            return False
        print("  regenerated into $defs/generated")

    for removed in remove_category_template_residue(schema, generated):
        print(f"  removed root {removed}")
    for override in property_overrides(schema, generated):
        print(f"  DECIDE property {override}")

    if json.dumps(schema, sort_keys=True) == json.dumps(stored, sort_keys=True):
        return False
    page.set_slot_content("jsonschema", schema)
    return True


if __name__ == "__main__":
    sys.exit(run_migration(
        description=__doc__.split("\n")[0],
        default_categories=DEFAULT_CATEGORIES,
        default_comment=DEFAULT_COMMENT,
        migrate_page=migrate_page,
        list_pages=list_category_pages,
    ))
