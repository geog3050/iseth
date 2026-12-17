"""
SEES 3050 Final Project
Flood exposure of trails and parks, Johnson County, Iowa

What this script does
    1. Runs a small hand-checked test
    2. Loads and checks the data (census tracts, FEMA flood zones, OSM trails and parks)
    3. Prepares the data (one projected CRS, clipped to the county)
    4. Builds the 100-year and 500-year flood scenarios
    5. Measures how much trail length (miles) and park area (acres) is inside each scenario
    6. Summarizes the exposure by park and by census tract
    7. Checks the results (exposed never exceeds total; does the FEMA "area not included"
       polygon overlap any trail or park?)
    8. Sensitivity analysis: repeats the 100-year analysis with flood zones buffered by
       50, 100, and 200 m and with a "whole feature if touched" rule, and reports how much
       the rankings change
    9. Saves tables and maps to the outputs folder

How to run (from the project folder, with the "geo" environment active):
    python flood_exposure.py

To run for another area, change the settings in CONFIG below (and the input files).
"""

import time
from pathlib import Path

import pandas as pd
import geopandas as gpd
import matplotlib

matplotlib.use("Agg")  # saves figures to files instead of opening windows
import matplotlib.pyplot as plt


# ======================================================================
# SETTINGS: everything you might want to change is here
# ======================================================================
CONFIG = {
    "state_fips": "19",                       # Iowa
    "county_fips": "103",                     # Johnson County
    "county_name": "Johnson County, Iowa",
    "analysis_crs": 26915,                    # UTM Zone 15N (meters)
    "raw_dir": Path("data/raw"),              # input files live here
    "out_dir": Path("outputs"),               # results are written here
    "county_file": "tl_2025_us_county.zip",
    "tract_file": "tl_2025_19_tract.zip",
    "flood_file": "19103C_20251225.zip",
    "flood_layer": "S_FLD_HAZ_AR.shp",        # flood zone polygons inside the FEMA zip
    "trail_tags": ["path", "footway", "cycleway"],
    "exclude_footway": ["sidewalk", "crossing"],
    "flood_simplify_m": 1,                    # smooth flood edges by 1 m (much faster); 0 = no smoothing
    "buffers_m": [0, 50, 100, 200],           # sensitivity: flood zone buffer distances (m)
    "sensitivity_scenario": "100yr",          # which scenario the sensitivity analysis uses
}

M_PER_MILE = 1609.344
M2_PER_ACRE = 4046.856
UNITS = {"line": "miles", "polygon": "acres"}


# ======================================================================
# SMALL HELPERS
# ======================================================================
def union_geoms(geoseries):
    """Merge many geometries into one shape."""
    if hasattr(geoseries, "union_all"):
        return geoseries.union_all()
    return geoseries.unary_union


def feature_kind(gdf):
    """Return 'line' or 'polygon'. This is the condition that picks length vs. area."""
    kinds = set(gdf.geom_type.str.replace("Multi", "", regex=False))
    if kinds == {"LineString"}:
        return "line"
    if kinds == {"Polygon"}:
        return "polygon"
    raise ValueError(f"Layer must be all lines or all polygons, but found: {sorted(kinds)}")


def measure(gdf, kind):
    """Length in miles for lines, area in acres for polygons (layer must be in meters)."""
    if kind == "line":
        return gdf.length / M_PER_MILE
    return gdf.area / M2_PER_ACRE


def polygons_gdf(geom, crs, name):
    """Turn one (multi)polygon into a GeoDataFrame of separate polygons (faster overlays)."""
    pieces = gpd.GeoSeries([geom], crs=crs).explode(index_parts=False)
    pieces = pieces[pieces.geom_type == "Polygon"]
    return gpd.GeoDataFrame({"scenario": [name] * len(pieces)}, geometry=list(pieces), crs=crs)


def check_layer(gdf, name, required=()):
    """Check a layer and print a summary. Raises clear errors if something is wrong."""
    if len(gdf) == 0:
        raise ValueError(f"[{name}] The layer is empty. Check the file name or the filter.")
    if gdf.crs is None:
        raise ValueError(f"[{name}] The layer has no coordinate system (CRS).")
    missing = [c for c in required if c not in gdf.columns]
    if missing:
        raise ValueError(
            f"[{name}] Missing column(s) {missing}. Columns found: {list(gdf.columns)}"
        )
    bad = gdf.geometry.isna() | gdf.geometry.is_empty
    if bad.any():
        print(f"[{name}] Removed {int(bad.sum())} record(s) with missing or empty geometry.")
        gdf = gdf[~bad].copy()
    print(f"[{name}] {len(gdf):,} records, CRS {gdf.crs.to_string()}")
    return gdf


# ======================================================================
# STEP 1: LOAD DATA
# ======================================================================
def load_osm(cfg, county_wgs84_geom):
    """Download OSM trails and parks once, then reuse the saved copies in data/raw."""
    trail_cache = cfg["raw_dir"] / "osm_trails.gpkg"
    park_cache = cfg["raw_dir"] / "osm_parks.gpkg"
    if trail_cache.exists() and park_cache.exists():
        print("Using saved OSM files in data/raw (delete them to download again).")
        return gpd.read_file(trail_cache), gpd.read_file(park_cache)

    import osmnx as ox  # imported here so the tests can run without it

    print("Downloading OSM trails and parks (this can take a minute or two)...")
    trails = ox.features_from_polygon(county_wgs84_geom, tags={"highway": cfg["trail_tags"]})
    parks = ox.features_from_polygon(county_wgs84_geom, tags={"leisure": "park"})

    trails = trails[trails.geom_type.isin(["LineString", "MultiLineString"])].reset_index(drop=True)
    parks = parks[parks.geom_type.isin(["Polygon", "MultiPolygon"])].reset_index(drop=True)
    if "footway" in trails.columns:  # drop city sidewalks and street crossings
        trails = trails[~trails["footway"].isin(cfg["exclude_footway"])]

    def keep(gdf, cols):
        return gdf[[c for c in cols if c in gdf.columns] + ["geometry"]].copy()

    trails = keep(trails, ["highway", "name"])
    parks = keep(parks, ["name"])
    trails.to_file(trail_cache, driver="GPKG")
    parks.to_file(park_cache, driver="GPKG")
    return trails, parks


def load_data(cfg):
    """Read every input layer, check it, and return them in a dictionary."""
    raw = cfg["raw_dir"]
    for fname in (cfg["county_file"], cfg["tract_file"], cfg["flood_file"]):
        if not (raw / fname).exists():
            raise FileNotFoundError(
                f"Missing input file: {raw / fname}. See the README for where to download it."
            )

    counties = check_layer(gpd.read_file(raw / cfg["county_file"]), "counties",
                           ["STATEFP", "COUNTYFP"])
    county = counties[(counties["STATEFP"] == cfg["state_fips"])
                      & (counties["COUNTYFP"] == cfg["county_fips"])]
    county = check_layer(county, "county boundary")

    tracts = check_layer(gpd.read_file(raw / cfg["tract_file"]), "tracts",
                         ["GEOID", "COUNTYFP"])
    tracts = check_layer(tracts[tracts["COUNTYFP"] == cfg["county_fips"]], "county tracts",
                         ["GEOID"])
    if not tracts["GEOID"].is_unique:
        raise ValueError("[county tracts] GEOID values are not unique, so joins would fail.")

    flood_path = f"zip://{(raw / cfg['flood_file']).as_posix()}!{cfg['flood_layer']}"
    flood = check_layer(gpd.read_file(flood_path), "flood zones",
                        ["FLD_ZONE", "ZONE_SUBTY", "SFHA_TF"])

    trails, parks = load_osm(cfg, union_geoms(county.to_crs(4326).geometry))
    trails = check_layer(trails, "OSM trails", ["highway"])
    parks = check_layer(parks, "OSM parks")

    return {"county": county, "tracts": tracts, "flood": flood, "trails": trails, "parks": parks}


# ======================================================================
# STEP 2: PREPARE DATA
# ======================================================================
def prepare_data(layers, crs):
    """Reproject everything to one CRS, clip trails and parks to the county, add IDs."""
    d = {key: gdf.to_crs(crs) for key, gdf in layers.items()}
    county_geom = union_geoms(d["county"].geometry)

    d["flood"]["geometry"] = d["flood"].geometry.make_valid()  # fixes invalid polygons

    for key in ("trails", "parks"):
        clipped = gpd.clip(d[key], county_geom, keep_geom_type=True)
        clipped = clipped[~clipped.is_empty].reset_index(drop=True)
        if "name" not in clipped.columns:
            clipped["name"] = None
        clipped["feat_id"] = clipped.index
        d[key] = clipped
    d["parks"]["name"] = d["parks"]["name"].fillna("Unnamed park")

    d["county_geom"] = county_geom
    print(f"Prepared data in CRS EPSG:{crs}. Trails: {len(d['trails']):,}, parks: {len(d['parks']):,}")
    return d


# ======================================================================
# STEP 3: FLOOD SCENARIOS
# ======================================================================
def build_scenarios(flood, county_geom, simplify_m=0):
    """Return {'100yr': zone, '500yr': zone}. The 500-year zone includes the 100-year zone.
    simplify_m smooths the very detailed FEMA edges (in meters); 0 means no smoothing."""
    flood100 = flood[flood["SFHA_TF"] == "T"]
    flood02 = flood[flood["ZONE_SUBTY"] == "0.2 PCT ANNUAL CHANCE FLOOD HAZARD"]
    parts = {"100yr": flood100, "500yr": pd.concat([flood100, flood02])}

    scenarios = {}
    for name, gdf in parts.items():
        if len(gdf) == 0:
            raise ValueError(f"[{name}] No flood polygons matched. Check SFHA_TF and ZONE_SUBTY values.")
        merged = union_geoms(gdf.geometry).intersection(county_geom)
        if simplify_m:
            merged = merged.simplify(simplify_m)
        scenarios[name] = polygons_gdf(merged, flood.crs, name)
        area = scenarios[name].area.sum() / M2_PER_ACRE
        print(f"[{name}] {len(gdf):,} source polygons, {area:,.1f} acres inside the county")
    return scenarios


def buffer_zone(zone, dist_m):
    """Grow a flood zone outward by dist_m meters (accounts for uncertain flood boundaries).
    The FEMA shapes have an enormous number of tiny vertices, so the zone is first smoothed
    by 5 m, which is negligible next to a 50-200 m buffer but makes this step run in seconds."""
    merged = union_geoms(zone.geometry).simplify(5)
    shape = gpd.GeoSeries([merged], crs=zone.crs)
    try:
        grown = shape.buffer(dist_m, quad_segs=2).iloc[0]
    except TypeError:  # older GeoPandas versions call this argument "resolution"
        grown = shape.buffer(dist_m, resolution=2).iloc[0]
    return polygons_gdf(grown, zone.crs, f"{zone['scenario'].iloc[0]}+{dist_m}m")


# ======================================================================
# STEP 4: EXPOSURE (the reusable function)
# ======================================================================
def calc_exposure(features, flood_zone):
    """
    Measure how much of each feature lies inside a flood zone.

    Inputs:  features    GeoDataFrame of lines (trails) or polygons (parks) with a 'feat_id' column
             flood_zone  GeoDataFrame of flood polygons, in the same CRS (meters)
    Outputs: exposed     GeoDataFrame of the pieces inside the flood zone ('exposed_amt' column)
             stats       dictionary with total, exposed amount, percent exposed, and unit
    Lines are measured in miles, polygons in acres.
    """
    if features.crs != flood_zone.crs:
        raise ValueError("Features and flood zone must use the same CRS. Run prepare_data first.")
    kind = feature_kind(features)

    exposed = gpd.overlay(features[["feat_id", "geometry"]], flood_zone[["geometry"]],
                          how="intersection", keep_geom_type=True)
    exposed["exposed_amt"] = measure(exposed, kind)

    total = float(measure(features, kind).sum())
    exposed_total = float(exposed["exposed_amt"].sum())
    stats = {"kind": kind, "unit": UNITS[kind], "total": total,
             "exposed": exposed_total, "pct_exposed": 100 * exposed_total / total}
    return exposed, stats


def touching_total(features, flood_zone):
    """Alternative rule: count a whole feature as exposed if ANY part touches the flood zone."""
    kind = feature_kind(features)
    hits = gpd.sjoin(features[["feat_id", "geometry"]], flood_zone[["geometry"]],
                     how="inner", predicate="intersects")
    chosen = features[features["feat_id"].isin(hits["feat_id"].unique())]
    amount = float(measure(chosen, kind).sum()) if len(chosen) else 0.0
    total = float(measure(features, kind).sum())
    return amount, 100 * amount / total


def feature_table(features, exposed, kind="polygon"):
    """One row per feature: total size, exposed size, and percent exposed (for parks)."""
    tab = features[["feat_id", "name"]].copy()
    tab["total"] = measure(features, kind).values
    by_feature = exposed.groupby("feat_id")["exposed_amt"].sum()
    tab["exposed"] = tab["feat_id"].map(by_feature).fillna(0)
    tab["pct_exposed"] = 100 * tab["exposed"] / tab["total"]
    return tab.sort_values("pct_exposed", ascending=False).reset_index(drop=True)


# ======================================================================
# STEP 5: SUMMARIZE BY CENSUS TRACT
# ======================================================================
def summarize_by_tract(exposed, tracts, kind):
    """Total length (miles) or area (acres) of the given pieces in each census tract."""
    if "GEOID" not in tracts.columns:
        raise ValueError("Tracts need a GEOID column.")
    pieces = gpd.overlay(exposed[["geometry"]], tracts[["GEOID", "geometry"]],
                         how="intersection", keep_geom_type=True)
    pieces["amt"] = measure(pieces, kind)
    return pieces.groupby("GEOID")["amt"].sum().reindex(tracts["GEOID"]).fillna(0)


# ======================================================================
# STEP 6: CHECKS ON THE RESULTS
# ======================================================================
def check_exposure_logic(features, exposed, name="features"):
    """The exposed length/area of any single feature can never be larger than the feature."""
    kind = feature_kind(features)
    total = pd.Series(measure(features, kind).values, index=features["feat_id"].values)
    by_feature = exposed.groupby("feat_id")["exposed_amt"].sum()
    too_big = by_feature[by_feature > total.loc[by_feature.index] * (1 + 1e-6) + 1e-9]
    if len(too_big):
        raise ValueError(f"[{name}] {len(too_big)} feature(s) have more exposed than total "
                         f"length/area (feat_id examples: {list(too_big.index[:5])}).")
    print(f"[check] {name}: exposed never exceeds total for any of the {len(total):,} features")


def check_unmapped_area(flood, trails, parks, out_dir):
    """Does the FEMA 'AREA NOT INCLUDED' polygon overlap any trail or park?"""
    gap = flood[flood["FLD_ZONE"] == "AREA NOT INCLUDED"]
    lines = []
    if len(gap) == 0:
        lines.append("No 'AREA NOT INCLUDED' polygon found in the flood layer.")
    else:
        area = gap.area.sum() / M2_PER_ACRE
        lines.append(f"'AREA NOT INCLUDED' polygons: {len(gap)} ({area:,.1f} acres)")
        for name, feats in (("trail segments", trails), ("parks", parks)):
            hits = gpd.sjoin(feats[["feat_id", "geometry"]], gap[["geometry"]],
                             how="inner", predicate="intersects")
            lines.append(f"  {name} touching it: {hits['feat_id'].nunique()}")
    text = "\n".join(lines)
    print("[check] " + text.replace("\n", "\n        "))
    (out_dir / "unmapped_area_check.txt").write_text(text + "\n")


# ======================================================================
# STEP 7: SENSITIVITY ANALYSIS (how much do choices change the answer?)
# ======================================================================
def run_sensitivity(cfg, data, scenarios, baseline=None):
    """
    Repeat the exposure analysis for one scenario while changing two choices:
      (a) flood zone buffer distance (0, 50, 100, 200 m), to account for uncertainty in
          flood boundaries and in OSM trail positions
      (b) overlay rule: length/area INSIDE the zone vs. WHOLE feature if any part touches it
    Then report how much the park ranking and the top tracts change from the baseline.
    """
    scn = cfg["sensitivity_scenario"]
    base_zone = scenarios[scn]
    features = {"trails": data["trails"], "parks": data["parks"]}

    rows, park_tabs, tract_tabs = [], {}, {}
    for dist in cfg["buffers_m"]:                      # loop over buffer distances
        zone = base_zone if dist == 0 else buffer_zone(base_zone, dist)
        for ftype, feats in features.items():          # loop over feature types
            start = time.time()
            print(f"Sensitivity: {ftype}, {scn} zone + {dist} m buffer...", flush=True)
            if dist == 0 and baseline and ftype in baseline:
                exposed, stats = baseline[ftype]      # reuse the main run instead of repeating it
            else:
                exposed, stats = calc_exposure(feats, zone)
            touched, touched_pct = touching_total(feats, zone)
            rows.append({"buffer_m": dist, "feature": ftype, "rule": "inside zone",
                         "unit": stats["unit"], "exposed": stats["exposed"],
                         "pct_exposed": stats["pct_exposed"]})
            rows.append({"buffer_m": dist, "feature": ftype, "rule": "whole feature if touched",
                         "unit": stats["unit"], "exposed": touched, "pct_exposed": touched_pct})
            if ftype == "parks":
                park_tabs[dist] = feature_table(feats, exposed)
            else:
                tract_tabs[dist] = summarize_by_tract(exposed, data["tracts"], "line")
            print(f"   done in {time.time() - start:.0f} seconds", flush=True)

    summary = pd.DataFrame(rows)

    base_parks = park_tabs[0].set_index("feat_id")["exposed"]
    base_top10 = set(park_tabs[0].sort_values("exposed", ascending=False).head(10)["feat_id"])
    base_top3 = set(tract_tabs[0].sort_values(ascending=False).head(3).index)
    change = []
    for dist in cfg["buffers_m"]:
        parks_now = park_tabs[dist].set_index("feat_id")["exposed"].reindex(base_parks.index)
        top10 = set(park_tabs[dist].sort_values("exposed", ascending=False).head(10)["feat_id"])
        top3 = set(tract_tabs[dist].sort_values(ascending=False).head(3).index)
        change.append({
            "buffer_m": dist,
            "top10_parks_in_common_with_baseline": len(top10 & base_top10),
            "park_rank_spearman_vs_baseline": round(base_parks.corr(parks_now, method="spearman"), 3),
            "top3_tracts_in_common_with_baseline": len(top3 & base_top3),
        })
    return summary, pd.DataFrame(change)


def plot_sensitivity(summary, path):
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    for ax, ftype in zip(axes, ("trails", "parks")):
        sub = summary[summary["feature"] == ftype]
        for rule, style in (("inside zone", "-o"), ("whole feature if touched", "--s")):
            part = sub[sub["rule"] == rule]
            ax.plot(part["buffer_m"], part["pct_exposed"], style, label=rule)
        ax.set_title(f"Percent of {ftype} exposed", fontsize=10)
        ax.set_xlabel("Flood zone buffer (m)")
        ax.set_ylabel("% exposed")
        ax.legend(fontsize=8)
    plt.tight_layout()
    fig.savefig(path, dpi=300, bbox_inches="tight")
    plt.close(fig)


# ======================================================================
# STEP 8: OUTPUTS
# ======================================================================
def plot_trails(data, exposed, path):
    fig, axes = plt.subplots(1, 2, figsize=(11, 6))
    for ax, scn in zip(axes, ("100yr", "500yr")):
        data["tracts"].plot(ax=ax, facecolor="none", edgecolor="lightgrey", linewidth=0.5)
        data["trails"].plot(ax=ax, color="grey", linewidth=0.4, label="Trails (not exposed)")
        exposed[("trails", scn)].plot(ax=ax, color="red", linewidth=1.2, label="Trails in flood zone")
        ax.set_title(f"Trails in the {scn.replace('yr', '-year')} flood zone", fontsize=10)
        ax.set_xlabel("Easting (m)")
        ax.set_ylabel("Northing (m)")
        ax.legend(fontsize=7, loc="lower left")
        ax.tick_params(axis="x", labelrotation=45, labelsize=7)
    plt.tight_layout()
    fig.savefig(path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def plot_parks(data, park_tabs, path):
    fig, axes = plt.subplots(1, 2, figsize=(11, 6))
    for ax, scn in zip(axes, ("100yr", "500yr")):
        data["tracts"].plot(ax=ax, facecolor="none", edgecolor="lightgrey", linewidth=0.5)
        parks = data["parks"].merge(park_tabs[scn][["feat_id", "pct_exposed"]], on="feat_id")
        parks.plot(ax=ax, column="pct_exposed", cmap="YlOrRd", vmin=0, vmax=100, legend=True,
                   legend_kwds={"label": "% of park area in flood zone", "shrink": 0.6})
        ax.set_title(f"Park exposure, {scn.replace('yr', '-year')} flood zone", fontsize=10)
        ax.set_xlabel("Easting (m)")
        ax.set_ylabel("Northing (m)")
        ax.tick_params(axis="x", labelrotation=45, labelsize=7)
    plt.tight_layout()
    fig.savefig(path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def plot_tracts(data, tract_tabs, column, label, path):
    fig, axes = plt.subplots(1, 2, figsize=(11, 6))
    for ax, scn in zip(axes, ("100yr", "500yr")):
        t = data["tracts"].copy()
        t[column] = t["GEOID"].map(tract_tabs[scn][column])
        t.plot(ax=ax, column=column, cmap="Blues", edgecolor="grey", linewidth=0.4,
               legend=True, legend_kwds={"label": label, "shrink": 0.6})
        ax.set_title(f"{label} by tract, {scn.replace('yr', '-year')}", fontsize=10)
        ax.set_xlabel("Easting (m)")
        ax.set_ylabel("Northing (m)")
        ax.tick_params(axis="x", labelrotation=45, labelsize=7)
    plt.tight_layout()
    fig.savefig(path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_outputs(cfg, data, summary, park_tabs, tract_tabs, exposed):
    out = cfg["out_dir"]
    out.mkdir(parents=True, exist_ok=True)

    summary.round(2).to_csv(out / "exposure_summary.csv", index=False)
    for scn in park_tabs:
        park_tabs[scn].round(2).to_csv(out / f"park_exposure_{scn}.csv", index=False)
        tract_tabs[scn].round(2).to_csv(out / f"tract_exposure_{scn}.csv")

    plot_trails(data, exposed, out / "fig_trails_exposed.png")
    plot_parks(data, park_tabs, out / "fig_parks_exposed.png")
    plot_tracts(data, tract_tabs, "trail_miles", "Exposed trail length (miles)",
                out / "fig_tract_exposure.png")
    plot_tracts(data, tract_tabs, "trail_pct_exposed", "% of tract's trail length exposed",
                out / "fig_tract_pct_exposed.png")
    print(f"Saved tables and maps to {out}/")


# ======================================================================
# THE WHOLE WORKFLOW
# ======================================================================
def run_pipeline(cfg, layers):
    out = cfg["out_dir"]
    out.mkdir(parents=True, exist_ok=True)

    data = prepare_data(layers, cfg["analysis_crs"])
    scenarios = build_scenarios(data["flood"], data["county_geom"], cfg.get("flood_simplify_m", 0))

    features = {"trails": data["trails"], "parks": data["parks"]}
    rows, exposed, all_stats = [], {}, {}
    for scn, zone in scenarios.items():          # loop over flood scenarios
        for ftype, feats in features.items():    # loop over feature types
            start = time.time()
            print(f"Working on {ftype} in the {scn} zone...", flush=True)
            exposed[(ftype, scn)], stats = calc_exposure(feats, zone)
            all_stats[(ftype, scn)] = stats
            check_exposure_logic(feats, exposed[(ftype, scn)], f"{ftype} {scn}")
            rows.append({"scenario": scn, "feature": ftype, **stats})
            print(f"   done in {time.time() - start:.0f} seconds", flush=True)
    summary = pd.DataFrame(rows).drop(columns="kind")

    trail_total_by_tract = summarize_by_tract(data["trails"], data["tracts"], "line")
    park_tabs, tract_tabs = {}, {}
    for scn in scenarios:
        park_tabs[scn] = feature_table(data["parks"], exposed[("parks", scn)])
        tab = pd.DataFrame({
            "trail_miles": summarize_by_tract(exposed[("trails", scn)], data["tracts"], "line"),
            "park_acres": summarize_by_tract(exposed[("parks", scn)], data["tracts"], "polygon"),
        })
        tab["trail_miles_total"] = trail_total_by_tract
        tab["trail_pct_exposed"] = (100 * tab["trail_miles"] / tab["trail_miles_total"]).where(
            tab["trail_miles_total"] > 0)
        tract_tabs[scn] = tab

    print("\nEXPOSURE SUMMARY")
    print(summary.round(2).to_string(index=False))
    make_outputs(cfg, data, summary, park_tabs, tract_tabs, exposed)

    check_unmapped_area(data["flood"], data["trails"], data["parks"], out)

    print("\nSENSITIVITY ANALYSIS")
    base_scn = cfg["sensitivity_scenario"]
    baseline = {f: (exposed[(f, base_scn)], all_stats[(f, base_scn)]) for f in features}
    sens, change = run_sensitivity(cfg, data, scenarios, baseline)
    sens.round(2).to_csv(out / "sensitivity_summary.csv", index=False)
    change.to_csv(out / "sensitivity_rankings.csv", index=False)
    plot_sensitivity(sens, out / "fig_sensitivity.png")
    print(sens.round(2).to_string(index=False))
    print()
    print(change.to_string(index=False))
    return summary


# ======================================================================
# TEST: checked against numbers worked out by hand
# ======================================================================
def run_tests(cfg):
    """
    Tiny made-up example in meters, so the answers can be checked by hand:
      trail: a 100 m line from (0,0) to (100,0)
      park:  a box from (0,0) to (100,50), area 5,000 m2
      flood: a box from (40,-60) to (70,20)
      tracts: A is x < 50 and B is x >= 50
    By hand: trail inside flood = 30 m (30%); park inside flood = 30 x 20 = 600 m2 (12%);
             tract A holds 10 m of exposed trail and tract B holds 20 m;
             a 10 m flood buffer makes the trail 50 m inside (50%);
             the 'whole feature if touched' rule counts the whole trail (100%).
    """
    from shapely.geometry import LineString, box

    crs = cfg["analysis_crs"]
    trail = gpd.GeoDataFrame({"feat_id": [0]}, geometry=[LineString([(0, 0), (100, 0)])], crs=crs)
    park = gpd.GeoDataFrame({"feat_id": [0], "name": ["Test park"]},
                            geometry=[box(0, 0, 100, 50)], crs=crs)
    flood = gpd.GeoDataFrame({"scenario": ["test"]}, geometry=[box(40, -60, 70, 20)], crs=crs)
    tracts = gpd.GeoDataFrame({"GEOID": ["A", "B"]},
                              geometry=[box(-10, -100, 50, 100), box(50, -100, 110, 100)], crs=crs)

    results, all_pass = [], True

    def compare(label, expected, got):
        nonlocal all_pass
        ok = abs(expected - got) < 1e-6
        all_pass = all_pass and ok
        results.append(f"{label}: expected {expected:.4f}, got {got:.4f} -> {'PASS' if ok else 'FAIL'}")

    exp_t, st_t = calc_exposure(trail, flood)
    compare("Trail percent exposed", 30.0, st_t["pct_exposed"])
    compare("Trail exposed length (miles)", 30 / M_PER_MILE, st_t["exposed"])

    exp_p, st_p = calc_exposure(park, flood)
    compare("Park percent exposed", 12.0, st_p["pct_exposed"])
    compare("Park exposed area (acres)", 600 / M2_PER_ACRE, st_p["exposed"])

    by_tract = summarize_by_tract(exp_t, tracts, "line")
    compare("Tract A exposed trail (miles)", 10 / M_PER_MILE, by_tract["A"])
    compare("Tract B exposed trail (miles)", 20 / M_PER_MILE, by_tract["B"])

    _, st_buf = calc_exposure(trail, buffer_zone(flood, 10))
    compare("Trail percent exposed with a 10 m flood buffer", 50.0, st_buf["pct_exposed"])

    _, touched_pct = touching_total(trail, flood)
    compare("Trail percent exposed, whole-feature rule", 100.0, touched_pct)

    try:
        check_exposure_logic(trail, exp_t, "test trail")
        logic_ok = True
    except ValueError:
        logic_ok = False
    all_pass = all_pass and logic_ok
    results.append(f"check_exposure_logic accepts a correct result -> {'PASS' if logic_ok else 'FAIL'}")

    try:
        check_layer(trail, "test layer", ["column_that_does_not_exist"])
        raised = False
    except ValueError:
        raised = True
    all_pass = all_pass and raised
    results.append(f"check_layer raises an error for a missing column -> {'PASS' if raised else 'FAIL'}")

    cfg["out_dir"].mkdir(parents=True, exist_ok=True)
    text = "HAND-CHECKED TEST RESULTS\n" + "\n".join(results)
    (cfg["out_dir"] / "test_results.txt").write_text(text + "\n")
    print(text)
    if not all_pass:
        raise AssertionError("A test failed. See outputs/test_results.txt.")
    print("All tests passed.\n")


def main(cfg=CONFIG):
    run_tests(cfg)
    layers = load_data(cfg)
    run_pipeline(cfg, layers)
    print("\nDone.")


if __name__ == "__main__":
    main()
