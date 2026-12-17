SEES 3050 FINAL PROJECT
Flood exposure of trails and parks, Johnson County, Iowa
Author: Isabel Seth

WHAT THIS PROJECT DOES
This Python workflow measures how much trail length (miles) and park area (acres)
falls inside the FEMA 100-year and 500-year flood zones, and summarizes the
exposure by park and by census tract. Settings are kept in one place (CONFIG in
flood_exposure.py), so the workflow can be rerun for another county.

OBJECTIVES
1. Trail exposure: length and percent of trails inside each flood scenario.
2. Park exposure: area and percent of each park inside each flood scenario.
3. Tract pattern: exposed trail length and park area in each census tract.

FOLDER LAYOUT
  flood_exposure.py      main script (all functions and the workflow)
  README.txt             this file
  data/raw/              input files (never edited by the code)
  outputs/               all results (tables, maps, test results)

LIBRARIES
Python 3.12, geopandas, shapely, pandas, matplotlib, osmnx, pyogrio
Install with conda:
  conda create -n geo -c conda-forge python=3.12 geopandas -y
  conda activate geo
  conda install -c conda-forge osmnx matplotlib ipykernel -y

DATA (put these three files in data/raw/)
1. County boundaries: U.S. Census Bureau TIGER/Line, "Counties (and equivalent)",
   national file. Saved as tl_2025_us_county.zip
   https://www.census.gov/cgi-bin/geo/shapefiles/index.php
2. Census tracts: U.S. Census Bureau TIGER/Line, "Census Tracts", Iowa.
   Saved as tl_2025_19_tract.zip (same page as above)
3. Flood zones: FEMA National Flood Hazard Layer, county download for Johnson County
   (FEMA ID 19103C), from the FEMA Flood Map Service Center (https://msc.fema.gov),
   under Effective Products > NFHL Data-County. Saved as 19103C_20251225.zip.
   The code reads the layer S_FLD_HAZ_AR.shp inside the zip.
4. Trails and parks: OpenStreetMap, downloaded automatically with OSMnx the first
   time the script runs (data accessed December 3, 2026). The download is saved as
   data/raw/osm_trails.gpkg and data/raw/osm_parks.gpkg and reused after that.
   Delete those two files to download fresh data.
If a file name is different on your computer, change it in CONFIG.

HOW TO RUN
  1. Open a terminal in the project folder.
  2. conda activate geo
  3. python flood_exposure.py
The script first runs a small hand-checked test (outputs/test_results.txt), then the
full workflow. The first run takes longer because OSM data is downloaded.

WORKFLOW (matches the workflow diagram in the report)
  load_data           read and check every input layer (stops with a clear message if
                      a file, column, or CRS is missing)
  prepare_data        reproject to UTM Zone 15N (EPSG:26915), fix invalid geometry,
                      clip trails and parks to the county
  build_scenarios     100-year = SFHA_TF "T"; 500-year = 100-year plus polygons whose
                      ZONE_SUBTY is "0.2 PCT ANNUAL CHANCE FLOOD HAZARD"
  calc_exposure       intersect features with a flood zone; length for lines,
                      area for polygons (loop over scenarios and feature types)
  feature_table       percent of each park inside each flood zone
  summarize_by_tract  sum exposed length and area by census tract (GEOID)
  check_exposure_logic  stops if any feature has more exposed length/area than its total
  check_unmapped_area   reports whether the FEMA "AREA NOT INCLUDED" polygon overlaps any
                      trail or park
  run_sensitivity     repeats the analysis for the 100-year zone with the flood zone
                      buffered by 0, 50, 100, and 200 m (loop), and with two overlay rules
                      ("length/area inside the zone" vs. "whole feature if any part
                      touches"); reports how much the park ranking and top tracts change
  make_outputs        save the tables and maps
  run_tests           hand-checked test on a small made-up example (includes the buffer
                      and whole-feature rules)

OUTPUTS (in outputs/)
  exposure_summary.csv                  Objective 1 and 2 totals by scenario
  park_exposure_100yr.csv / _500yr.csv  Objective 2, parks ranked by percent exposed
  tract_exposure_100yr.csv / _500yr.csv Objective 3, exposure by census tract
  fig_trails_exposed.png                map of exposed trails
  fig_parks_exposed.png                 map of parks colored by percent exposed
  fig_tract_exposure.png                map of exposed trail miles by tract
  fig_tract_pct_exposed.png             map of the percent of each tract's trails exposed
  sensitivity_summary.csv / fig_sensitivity.png   exposure for each buffer and overlay rule
  sensitivity_rankings.csv              how park and tract rankings change with the buffer
  unmapped_area_check.txt               result of the "AREA NOT INCLUDED" check
  test_results.txt                      result of the hand-checked test

SETTINGS TO CHANGE (CONFIG at the top of flood_exposure.py)
  state_fips, county_fips, analysis_crs, input file names, trail_tags, exclude_footway,
  buffers_m (sensitivity buffer distances), sensitivity_scenario, flood_simplify_m

KNOWN LIMITS
  FEMA zones are modeled hazard, not actual flooding, and include permanent water.
  OSM is volunteer-mapped, so trail coverage is uneven (sparse in rural areas).
  Elevation is not used, so raised features such as bridges count as exposed.
  Straight overlay only: no travel time or population allocation.

AI USE NOTE
  I used Claude (Anthropic) to help plan my objectives and write my final python script. 