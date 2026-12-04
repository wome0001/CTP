"""Compare generated binding surface against original SDK declarations."""
import hashlib
import importlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


# 对照当前 SDK 头文件检查绑定声明与字段；结果只适用于本次输入和版本。
def main():
    (ROOT / "evidence").mkdir(parents=True, exist_ok=True)
    report = {"check_type": "execution_self_check", "source": "user supplied SDK headers", "channels": {}}
    for role, part, label in (("td", "trader", "Trader"), ("md", "mduser", "Md")):
        module = importlib.import_module(f"ctp_native.thost{part}api")
        header = (ROOT / "sdk" / role / f"ThostFtdc{label}Api.h").read_text(encoding="gb18030")
        structs_header = (ROOT / "sdk" / role / "ThostFtdcUserApiStruct.h").read_text(encoding="gb18030")
        datatypes = (ROOT / "sdk" / role / "ThostFtdcUserApiDataType.h").read_text(encoding="gb18030")
        constants = sorted(set(re.findall(r"^#define\s+(THOST_FTDC_\w+)\s+[^\n]+", datatypes, re.M)))
        missing_constants = [n for n in constants if not hasattr(module, n)]
        spi_text, api_text = header.split(f"class {'TRADER' if role == 'td' else 'MD'}_API_EXPORT CThostFtdc{label}Api", 1)
        callbacks = sorted(set(re.findall(r"virtual\s+void\s+(On\w+)\s*\(", spi_text)))
        methods = sorted(set(re.findall(r"(?:virtual|static)\s+[^;{}\n]+?\b(\w+)\s*\(", api_text.split("protected:")[0])))
        structs = re.findall(r"struct\s+(CThostFtdc\w+)\s*\{(.*?)\};", structs_header, re.S)
        api_class = getattr(module, f"CThostFtdc{label}Api")
        spi_class = getattr(module, f"CThostFtdc{label}Spi")
        missing_methods = [n for n in methods if not callable(getattr(api_class, n, None))]
        missing_callbacks = [n for n in callbacks if not callable(getattr(spi_class, n, None))]
        missing_structs, missing_fields = [], []
        field_count = 0
        for name, body in structs:
            cls = getattr(module, name, None)
            if cls is None:
                missing_structs.append(name)
                continue
            fields = re.findall(r"\bTThostFtdc\w+\s+(\w+)\s*;", body)
            field_count += len(fields)
            missing_fields.extend(f"{name}.{n}" for n in fields if not isinstance(getattr(cls, n, None), property))
        report["channels"][role] = {
            "native_version": api_class.GetApiVersion(), "api_methods": len(methods),
            "requests": sum(n.startswith("Req") for n in methods), "spi_callbacks": len(callbacks),
            "structs": len(structs), "fields": field_count,
            "constants": len(constants), "missing_constants": missing_constants,
            "missing_methods": missing_methods, "missing_callbacks": missing_callbacks,
            "missing_structs": missing_structs, "missing_fields": missing_fields,
            "api_method_names": methods, "callback_names": callbacks,
            "native_files": [{"path": str(p.relative_to(ROOT)), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                             for p in sorted((ROOT / "src" / "ctp_native").glob("*")) if p.suffix in (".dll", ".pyd")],
        }
    report["passed"] = all(not row[key] for row in report["channels"].values()
                           for key in ("missing_methods", "missing_callbacks", "missing_structs", "missing_fields", "missing_constants"))
    (ROOT / "evidence" / "sdk_coverage.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"passed": report["passed"], "channels": {
        k: {key: value for key, value in row.items() if key not in ("api_method_names", "callback_names", "native_files")}
        for k, row in report["channels"].items()}}, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
