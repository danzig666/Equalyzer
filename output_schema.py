"""Pure helpers for attribute preservation and collision-safe result fields."""
DIAGNOSTIC_FIELDS = (
    ("source_fid", "LongLong"), ("part_id", "Int"), ("source_part", "Int"),
    ("component_id", "Int"), ("area_val", "Double"), ("area_txt", "String"),
    ("target_val", "Double"), ("delta_val", "Double"),
    ("part_method", "String"), ("remainder", "Bool"),
)


def diagnostic_names(existing_names):
    used = {name.casefold() for name in existing_names}
    mapping = {}
    for name, _kind in DIAGNOSTIC_FIELDS:
        candidate, suffix = name, 2
        while candidate.casefold() in used:
            candidate = "{}_{}".format(name, suffix)
            suffix += 1
        used.add(candidate.casefold())
        mapping[name] = candidate
    return mapping


def diagnostic_values(part, global_id, unit):
    return [int(part.source_id), global_id, part.part_index, part.component,
            float(part.area), "{} · {:.4f} {}".format(global_id, part.area, unit),
            float(part.target_area), float(part.area_error), part.method,
            bool(part.is_remainder)]
