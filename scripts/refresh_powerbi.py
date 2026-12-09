"""Refresh the portable Power BI model from the verified SQL CSVs."""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.snapshot import ROOT, sha256, write_json

PROJECT = ROOT / "dashboard" / "Commerce"
SCHEMA = {
    "全期": ("analysis_metrics_overview.csv", [
        ("gmv", "成交金额", "double"), ("paying_users", "购买人数", "int64"), ("aov", "客单价", "double")]),
    "每日": ("analysis_metrics_daily.csv", [
        ("dt", "日期", "dateTime"), ("gmv", "当日成交金额", "double"), ("purchase_users", "当日购买人数", "int64")]),
    "漏斗": ("analysis_funnel_user.csv", [
        ("stage_order", "顺序", "int64"), ("stage", "阶段", "string"), ("users", "用户数", "int64"),
        ("previous_stage_rate", "上一步转化率", "double"), ("view_to_stage_rate", "浏览至本步转化率", "double")]),
}
M_TYPES = {"double": "type number", "int64": "Int64.Type", "dateTime": "type date", "string": "type text"}


def model_table(name, filename, schema, results, manifest):
    path = results / filename
    entry = manifest["files"][filename]
    if entry["status"] != "snapshot" or sha256(path) != entry["sha256"]:
        raise ValueError(f"Unverified dashboard input: {filename}")
    # Embedded CSV keeps the checked-in project portable. Setting the optional
    # Power Query parameter switches Desktop Refresh to an external CSV folder.
    encoded = base64.b64encode(path.read_text(encoding="utf-8-sig").encode()).decode("ascii")
    types = ", ".join(f'{{"{key}", {M_TYPES[kind]}}}' for key, _, kind in schema)
    query = ["let", f'    Bytes = if ResultsFolder = "" then Binary.FromText("{encoded}", BinaryEncoding.Base64)',
             f'            else File.Contents(ResultsFolder & "/{filename}"),',
             '    Csv = Csv.Document(Bytes, [Delimiter=",", Encoding=65001, QuoteStyle=QuoteStyle.Csv]),',
             '    Headers = Table.PromoteHeaders(Csv, [PromoteAllScalars=true]),',
             f'    Typed = Table.TransformColumnTypes(Headers, {{{types}}}, "en-US")', "in", "    Typed"]
    if name == "漏斗":
        query[-1] = ('    Table.TransformColumns(Typed, {{"stage", each Record.Field('
                     '[view="浏览", cart_after_view="浏览后加购", purchase_after_cart="加购后购买"], _), type text}})')
    columns = []
    for key, title, kind in schema:
        col = {"name": title, "dataType": kind, "sourceColumn": key, "summarizeBy": "none"}
        if kind != "string":
            col["formatString"] = {"dateTime": "yyyy-MM-dd", "int64": "#,0", "double": "#,0.00"}[kind]
        if key.endswith("_rate"):
            col["formatString"] = "0.00%"
        if key == "stage":
            col["sortByColumn"] = "顺序"
        columns.append(col)
    return {"name": name, "columns": columns, "partitions": [{"name": name, "mode": "import",
            "source": {"type": "m", "expression": query}}]}


def main():
    results = ROOT / "reports" / "sql_outputs"
    manifest = json.loads((results / "manifest.json").read_text(encoding="utf-8"))
    if not manifest.get("data_recomputed") or manifest.get("status") != "snapshot":
        raise ValueError("Dashboard requires a verified SQL snapshot")
    tables = [model_table(name, *spec, results, manifest) for name, spec in SCHEMA.items()]
    measures = [
        ("GMV", "全期", "成交金额", "#,0.00"), ("购买用户", "全期", "购买人数", "#,0"),
        ("平均客单价", "全期", "客单价", "#,0.00"), ("每日 GMV", "每日", "当日成交金额", "#,0.00"),
        ("每日购买用户", "每日", "当日购买人数", "#,0"), ("阶段人数", "漏斗", "用户数", "#,0"),
        ("环节转化率", "漏斗", "上一步转化率", "0.00%"), ("累计转化率", "漏斗", "浏览至本步转化率", "0.00%")]
    for measure, name, col, fmt in measures:
        table = next(t for t in tables if t["name"] == name)
        op = "SUM" if measure == "每日 GMV" else "SELECTEDVALUE"
        table.setdefault("measures", []).append({"name": measure, "expression": f"{op}('{name}'[{col}])", "formatString": fmt})
    model = {"name": "Commerce", "compatibilityLevel": 1601, "model": {"culture": "zh-CN",
             "defaultPowerBIDataSourceVersion": "powerBI_V3", "sourceQueryCulture": "en-US",
             "tables": tables, "expressions": [{"name": "ResultsFolder", "kind": "m",
             "expression": '"" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=false]'}],
             "annotations": [{"name": "SqlSnapshot", "value": manifest["run_id"]}]}}
    target = PROJECT / "Commerce.SemanticModel" / "model.bim"
    if target.exists():
        # Desktop adds lineage, layout and author-defined measures. Refresh only
        # the three snapshot partitions in an existing editable model.
        existing = json.loads(target.read_text(encoding="utf-8-sig"))
        current = {table["name"]: table for table in existing["model"]["tables"]}
        for table in tables:
            name = table["name"]
            partition = next(p for p in current[name]["partitions"] if p["name"] == name)
            partition["source"] = table["partitions"][0]["source"]
        annotations = existing["model"].setdefault("annotations", [])
        annotations[:] = [a for a in annotations if a["name"] != "SqlSnapshot"]
        annotations.append({"name": "SqlSnapshot", "value": manifest["run_id"]})
        model = existing
    write_json(target, model)
    print(f"Power BI: {len(tables)} tables, SQL snapshot {manifest['run_id']}")


if __name__ == "__main__":
    main()
