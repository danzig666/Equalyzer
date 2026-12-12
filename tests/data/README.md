# Synthetic projected cases

`crs_cases.json` contains 24 synthetic inputs per projected coordinate system. Replaying the stored WKT and direction coordinates requires only PyQGIS. The tests use native planar units and the default search level 3. No customer data is included in this file.

- P01–P13 cover rectangles, an oblique parcel, concavities, branched outlines, holes, separate islands and narrow or dense strips. Local dimensions were scaled to the CRS unit at each location.
- D01–D05 cover near multiples, one exact target, hooked arms around a hole, nearly proportional islands and a 65.877° rotated hole. The UTM case is also replayed after eastward shifts of 0.001, 0.01, 0.1, 1 and 10 metres.
- C01 and C02 should fail because a connected parallel split cannot meet the specified count. A count of zero in these records means rejection is expected.
- R01–R04 reproject the same four inputs and their two direction endpoints within each region. The Hungarian reference uses EPSG 23700, with transformations to 32634, 3035 and 3857. The New York reference uses EPSG 32118 and is also represented in EPSG 2263 (US survey feet). PROJ 9.6.0 generated the coordinates in x/y order with ballpark transforms disabled.

R01 is a 120 × 80 m rectangle before transformation. The 2,000 m² target gives five pieces in EOV and eleven in Web Mercator because the projected area changes. The New York metre and foot examples both give five pieces after converting the target.

The cases include the expected part and remainder counts. The smoke tests independently compare measured full parts with the nominal requested target. Geographic source controls use EPSG 4326 and 4258.
