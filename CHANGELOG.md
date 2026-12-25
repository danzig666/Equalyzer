# Changelog

## 1.6.6

- Add a "Smallest remainder" setting to target area mode. A remainder below it is shared equally among the parts of its polygon instead of becoming a hairline strip. It is off by default.
- Reject parts whose two sides are joined only by a strip thinner than 1 mm. The area tolerance could hide such a strip and make an impossible split look successful. Narrow necks already present in the source polygon are still accepted.
- Keep a correct local cut when rounding leaves zero-area debris beside it. Some rotated branching parcels were reported as impossible.
- Fix splitting layers that have unsigned integer or 32-bit float fields. It stopped with "Some attribute fields were not created".
- Refresh the target area screenshot and run the native tests in QGIS Desktop 4.4.1 on Linux.

## 1.6.5

- Let the preview table fill the available width and grow with the dialog.
- Remove duplicate row numbers and bring the starting-side controls and action buttons closer together.
- Show areas to two decimals by default, keep tiny areas visible and show unrounded values on hover.
- Hide redundant zeros in the target field while retaining eight decimal places of input precision.
- Refresh the English screenshots and test both layouts in English and Hungarian QGIS.

## 1.6.4

- Use Hungarian when the QGIS interface is Hungarian and English for every other QGIS language.
- Translate both tools, dialog controls, preview tables, tooltips, progress messages, validation errors and repair warnings.
- Replace both README screenshots with direct captures of the English plugin in QGIS 4.4.0.
- Add language selection and translation checks. Verify both split modes in English, Hungarian and German QGIS on Windows.

## 1.6.3

- Show how to split a parcel with an animated walkthrough, two worked examples and QGIS screenshots.
- Document Windows QGIS Desktop 4.4.0 testing in the English and Hungarian guides.
- Fix the native tests for localized area labels, including Hungarian `láb²` and English `ft²`.

The splitting algorithm and area tolerances are unchanged.

## 1.6.2

- Turn off the experimental flag in the QGIS plugin metadata.
- Update the English and Hungarian installation guides for version 1.6.2.

## 1.6.1

- Validate full parts against the requested area and report the measured error. Share tiny rounding differences across the full parts.
- Keep a complete single target from being marked as a remainder due to floating-point rounding.
- Apply the tolerance per part when allocating a multipart feature across separate islands.
- Cut both sides of a hole together while leaving unrelated branches attached.
- Handle rotated holes more reliably with paired cuts and skip collapsed candidate rings.
- Reuse continuous spans in the branch sweep and bound both stored cells and crossing work.
- Try the requested area fraction first to reduce geometry operations on regular parcels.
- Warn when the source layer uses Web Mercator, which can distort planar areas.
- Add regression coverage across six projected CRSs, two geographic source controls and millimetre-scale position changes.

## 1.6.0

- Added local parallel cuts, branch search and checks for shared edges and unchanged boundaries.
- Retained preview row highlighting and kept measurement in planar source-layer units.
