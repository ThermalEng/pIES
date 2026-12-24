# Device Catalog

> Code Boundary: `backend/iesplan/devices/`; File Contract: [Device Model YAML and Prototype Package](../formats/device-model-yaml.md)

`devices` owns parsing, five-stage ingestion validation, classification/tier metadata extraction, and immutable public descriptors (`DeviceDescriptor`) for self-contained engineering device prototypes (standalone `.device.yaml` files and `.device.zip` prototype packages). It is the sole prototype source of truth serving the Device Library Center, Device Market engineering selection cards, and Modeling Canvas Copy-on-Drop cloning.

## Responsibilities and Boundaries

- **Owns**: Stable prototype IDs, localized display names, intrinsic classification metadata (`category` across 6 functional classes, `tier` `generic`/`specialized`, `tags`), scalar `properties` (defaults, units, valid ranges, and engineering semantics), five `interfaces` classes (`in` / `out` / `bidirectional` / `predefined` / `blind`), restricted declarative `equations`, isomorphic default `asset_origin` / `predefined_interfaces` (`constant` only) / `regional_economics`, and canonical prototype documents (no bundled `data/*.csv` storage or validation).
- **Does not own**: Project canvas instance IDs and coordinates, subsequent project-local edits on cloned nodes, bus connection topologies, regional VAT rates and depreciation regimes (`finance`), calculation precision, or solver options (`CalculationConfig`).
- **One-way cloning and zero reverse locks**: Dropping a prototype into a project clones it once into a self-contained project node; assembly and computation consume only the node's inline definition without runtime lookups or uninstall locks against `devices`, and callers MUST NOT bypass public facades to read physical file paths.

## Validation Gate and Layered Library Mechanism

1. **Unified five-stage validation**: Public market downloads, local `.device.yaml` / `.device.zip` imports, dual-mode editor saves, and canvas "Save to Device Library" exports all share the exact same parser validating the YAML safe subset, classification enums, parameter/port dimensions, declarative equations, constant-only predefined bindings, and bipartite `regional_economics`.
2. **Separated library installation and palette residency**: The local catalog maintains the active `revision` per `(kind: "device_model", stable_id)`, while each member independently controls installation (`installed`), canvas quick-palette residency (`in_palette`, defaulting to `true` for `generic` and `false` for `specialized`), and star/pin ordering (`pinned`) so specialized prefabs never clutter the modeling canvas palette.
3. **Offline delivery**: First initialization imports the official base device prototype packages from the bundled offline suite. Administrators can enable, disable, or uninstall prototypes via standard artifact controls without breaking existing projects that already cloned nodes.

## Plannable Energy Storage Modeling Rules

Built-in batteries and other storage prototypes support both fixed-parameter simulation and capacity/power optimization through the unified equation contract:

- Stored energy uses explicit energy units, and capacity, rated power, initial state, SOC bounds, and charge/discharge efficiencies use affine relations—placing a plannable capacity variable in a denominator to form bilinear constraints is prohibited;
- Zero capacity means zero usable storage (initial stored energy scales to zero alongside capacity) without fabricating artificial SOC ratios or injecting undeclared terminal equality constraints.

## Workflow for Adding a New Device Prototype

1. Author a prototype per [Device Model YAML and Prototype Package](../formats/device-model-yaml.md) with a stable namespaced ID (no per-device semantic version) and explicit `category` and `tier`.
2. Define `properties`, five-kind `interfaces`, and restricted declarative `equations`, optionally adding default `asset_origin`, constant-only `predefined_interfaces`, and `regional_economics`, and package as `.device.zip` (documentation and `assets/` figures allowed; `data/*.csv` prohibited).
3. Pass five-stage ingestion validation and verify end-to-end flow across Device Market selection cards, Copy-on-Drop canvas cloning, assembly validation, and solving without modifying consumer device-type tables.
