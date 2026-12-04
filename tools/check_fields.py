"""Round-trip every SDK-declared struct field without creating any API instance."""
import importlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


# 检查原生结构字段及编码行为；字段测试不等于对应柜台业务已验收。
def main():
    (ROOT / "evidence").mkdir(parents=True, exist_ok=True)
    report = {"check_type": "execution_self_check", "scope": "All SDK structure setters/getters; no connection or business validation", "channels": {}}
    for role, part in (("td", "trader"), ("md", "mduser")):
        module = importlib.import_module("ctp_native.thost" + part + "api")
        data = (ROOT / "sdk" / role / "ThostFtdcUserApiDataType.h").read_text(encoding="gb18030")
        structs = (ROOT / "sdk" / role / "ThostFtdcUserApiStruct.h").read_text(encoding="gb18030")
        definitions = {name: (kind, int(size) if size else None) for kind, name, size in
                       re.findall(r"typedef\s+(char|double|int|short|long long)\s+(TThostFtdc\w+)\s*(?:\[(\d+)\])?\s*;", data)}
        count, failures = 0, []
        for name, body in re.findall(r"struct\s+(CThostFtdc\w+)\s*\{(.*?)\};", structs, re.S):
            row = getattr(module, name)()
            for type_name, field in re.findall(r"\b(TThostFtdc\w+)\s+(\w+)\s*;", body):
                count += 1
                try:
                    kind, capacity = definitions[type_name]
                    if type_name in ("TThostFtdcCombOffsetFlagType", "TThostFtdcCombHedgeFlagType"):
                        value = "00000"
                    elif kind == "char" and capacity:
                        value = "中" if capacity >= 3 else "A" if capacity >= 2 else ""
                    elif kind == "char":
                        value = "0"
                    elif kind == "double":
                        value = 1.25
                    else:
                        value = 1
                    setattr(row, field, value)
                    expected = value.encode("gb18030") if name == "CThostFtdcSettlementInfoField" and field == "Content" else value
                    if getattr(row, field) != expected:
                        failures.append({"field": name + "." + field, "problem": "round-trip differs"})
                except Exception as exc:
                    failures.append({"field": name + "." + field, "problem": type(exc).__name__})
        report["channels"][role] = {"fields_checked": count, "failures": failures}
    report["passed"] = all(not row["failures"] for row in report["channels"].values())
    (ROOT / "evidence" / "fields_self_check.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
