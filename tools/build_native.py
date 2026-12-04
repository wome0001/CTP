"""从用户官方总包构建 Windows/Linux x64 绑定；不连接任何前置。"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import platform
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


# 从指定官方压缩包按平台选取 SDK，定制 SWIG 类型映射并构建独立 TD/MD 绑定。
def main():
    windows = sys.platform == "win32"
    optimization = os.environ.get("CTP_BUILD_OPT", "1")
    if optimization not in ("0", "1", "2"):
        raise ValueError("CTP_BUILD_OPT must be 0, 1 or 2")
    if sys.platform not in ("win32", "linux") or sys.maxsize <= 2**32 or platform.machine().lower() not in ("amd64", "x86_64"):
        raise RuntimeError("The supplied SDK supports Windows/Linux x64 only")
    (ROOT / "evidence").mkdir(parents=True, exist_ok=True)
    sdk_root = ROOT / "sdk"
    evidence = []
    with zipfile.ZipFile(ROOT / "v6.7.13_P1_api_trader.zip") as outer:
        for role, suffix in (("td", "traderapi"), ("md", "mduserapi")):
            nested_name = next(n for n in outer.namelist() if n.endswith("_" + suffix + ".zip"))
            with zipfile.ZipFile(io.BytesIO(outer.read(nested_name))) as nested:
                dest = sdk_root / role
                dest.mkdir(parents=True, exist_ok=True)
                if windows:
                    payloads = [(n, nested.read(n)) for n in nested.namelist()
                                if f"{suffix}64_se_windows/" in n and not n.endswith("/")]
                else:
                    archive_name = next(n for n in nested.namelist() if n.endswith("linux64.tar"))
                    with tarfile.open(fileobj=io.BytesIO(nested.read(archive_name)), mode="r:*") as tar:
                        # Never extract archive paths. Only expected files are
                        # copied to a fixed project-owned SDK directory.
                        payloads = [(m.name, tar.extractfile(m).read()) for m in tar.getmembers()
                                    if m.isfile() and (m.name.endswith((".h", ".so", "/error.xml", "/error.dtd")))]
                if not payloads:
                    raise RuntimeError("Platform SDK not found in the official package")
                for name, data in payloads:
                    target = dest / name.rsplit("/", 1)[-1]
                    target.write_bytes(data)
                    evidence.append({"archive": nested_name, "member": name,
                                     "path": target.relative_to(ROOT).as_posix(),
                                     "sha256": hashlib.sha256(data).hexdigest()})

    output = ROOT / "src" / "ctp_native"
    output.mkdir(parents=True, exist_ok=True)
    swig = shutil.which("swig")
    if not swig:
        # The PyPI SWIG distribution exposes a Python entry point.
        swig = str(Path(sys.executable).parent / ("swig.exe" if windows else "swig"))
    if not Path(swig).exists():
        import swig as swig_package
        swig = str(Path(swig_package.__file__).parent / "data" / "bin" / ("swig.exe" if windows else "swig"))
    if not Path(swig).exists():
        raise RuntimeError("SWIG executable not found")
    extensions = []
    for role, api in (("td", "trader"), ("md", "mduser")):
        module = f"thost{api}api"
        # 公开仓库只带带许可证的绑定参考文件，不嵌套第三方 Git 仓库。
        source = ROOT / "third_party" / "openctp" / f"{module}.i"
        if not source.is_file():
            source = ROOT / "references" / "openctp" / "ctpapi-python" / f"{module}.i"
        text = source.read_text(encoding="utf-8")
        # 保留上游许可与类型映射来源；改用 Python 编解码器以减少额外运行依赖。
        # Reuse the BSD-licensed typemaps; use Python's GB18030 codec instead
        # of adding Boost as a build/runtime dependency.
        text = text.replace("#include <boost/locale.hpp>", "#include <cstring>")
        # Indentation differs between upstream MD and TD maps.
        import re
        text, count = re.subn(
            r'const std::string utf8_str = std::move\(boost::locale::conv::to_utf<char>\(\$1, "GBK"\)\);\s*'
            r'\$result = SWIG_FromCharPtrAndSize\(utf8_str.c_str\(\),utf8_str.size\(\)\);',
            '$result = PyUnicode_Decode($1, strlen($1), "gb18030", "strict");\n'
            '                if (!$result) SWIG_fail;', text)
        if count != 1 or "boost::" in text:
            raise RuntimeError("Upstream codec patch no longer matches")
        # 结算单可能分段并在字符边界拆开，先返回字节，由上层拼接后解码。
        output_map = r'''%typemap(out) char[ANY], char[] {
    size_t count = 0;
    while (count < $1_dim0 && $1[count] != '\0') ++count;
    if (strcmp("$symname", "CThostFtdcSettlementInfoField_Content_get") == 0) {
        $result = PyBytes_FromStringAndSize($1, count);
    } else {
        $result = PyUnicode_Decode($1, count, "gb18030", "strict");
    }
    if (!$result) SWIG_fail;
}
'''
        text, count = re.subn(r'%typemap\(out\) char\[ANY\], char\[\] \{.*?(?=\n%typemap)',
                              lambda match: output_map, text, count=1, flags=re.S)
        if count != 1:
            raise RuntimeError("Upstream char array output map no longer matches")
        # SWIG's default char-array input uses UTF-8, while CTP wire fields use
        # GB18030. Encode and bounds-check every fixed-size text field.
        input_map = r'''
%typemap(in) char[ANY] (std::string encoded) {
    if (!PyUnicode_Check($input)) {
        SWIG_exception_fail(SWIG_TypeError, "CTP text fields require str");
    }
    const bool packed_flags = $1_dim0 == 5 &&
        (strcmp("$1_name", "CombOffsetFlag") == 0 || strcmp("$1_name", "CombHedgeFlag") == 0);
    PyObject *bytes = PyUnicode_AsEncodedString($input, packed_flags ? "ascii" : "gb18030", "strict");
    if (!bytes) SWIG_fail;
    Py_ssize_t size = PyBytes_GET_SIZE(bytes);
    if (size > $1_dim0 || (!packed_flags && size == $1_dim0) || memchr(PyBytes_AS_STRING(bytes), 0, size)) {
        Py_DECREF(bytes);
        SWIG_exception_fail(SWIG_ValueError, "CTP text field exceeds byte capacity or contains NUL");
    }
    encoded.assign($1_dim0, '\0');
    memcpy(&encoded[0], PyBytes_AS_STRING(bytes), size);
    Py_DECREF(bytes);
    $1 = const_cast<char *>(encoded.c_str());
}
'''
        text = text.replace('%include "ThostFtdcUserApiDataType.h"', input_map + '\n%include "ThostFtdcUserApiDataType.h"')
        # The official SDK contains eight multi-character C++ literals such as
        # '102001'. Their compiler-dependent integer form is not a Python bank
        # transaction code. Export their exact token text as six-character str.
        datatype = (sdk_root / role / "ThostFtdcUserApiDataType.h").read_text(encoding="gb18030")
        codes = re.findall(r"^#define\s+(THOST_\w+)\s+'([^'\n]{2,})'", datatype, re.M)
        if codes:
            text += '\n%pythoncode %{\n' + '\n'.join(f'{name} = {value!r}' for name, value in codes) + '\n%}\n'
        # Preserve upstream copyright and licence verbatim in generated sources.
        build = ROOT / "build" / "native" / role
        build.mkdir(parents=True, exist_ok=True)
        interface = build / f"{module}.i"
        interface.write_text(text, encoding="utf-8")
        wrapper = build / f"{module}_wrap.cxx"
        subprocess.run([swig, "-threads", "-c++", "-python", f"-I{sdk_root / role}",
                        "-outdir", str(output), "-o", str(wrapper), str(interface)], check=True)
        # SWIG compares mangled names even across separate runtime tables.
        # Namespace the metadata names, not the actual SDK C++ ABI symbols.
        cxx = wrapper.read_text(encoding="utf-8")
        cxx, type_count = re.subn(r'"_p_(CThostFtdc\w+)"',
                                 lambda match: '"_p_ctp_' + role + '_' + match[1] + '"', cxx)
        if type_count < 500:
            raise RuntimeError("SDK type metadata isolation did not match generated code")
        wrapper.write_text(cxx, encoding="utf-8")
        from setuptools import Extension
        library_name = f"thost{api}api_se"
        library_options = {"libraries": [library_name]} if windows else {
            # 原厂 SO 没有 SONAME；绝对路径链接会写入不可迁移的 DT_NEEDED。
            # 使用 GNU ld 精确库名搜索，依赖只保留 basename，再由 $ORIGIN 解析。
            "extra_link_args": ["-Wl,-l:" + library_name + ".so"],
            "runtime_library_dirs": ["$ORIGIN"],
        }
        extensions.append(Extension(f"ctp_native._{module}", [str(wrapper)],
                                    include_dirs=[str(sdk_root / role)],
                                    library_dirs=[str(sdk_root / role)],
                                    language="c++", **library_options,
                                    # Different SDK roles can declare identically
                                    # named structs with different layouts. Never
                                    # share SWIG pointer conversion tables.
                                    define_macros=[("SWIG_TYPE_TABLE", "ctp_local_6713_" + role)],
                                    extra_compile_args=["/bigobj", "/O" + ("d" if optimization == "0" else optimization), "/std:c++14"] if windows else ["-O" + optimization, "-g0", "-std=c++14"]))
        shutil.copy2(sdk_root / role / (library_name + (".dll" if windows else ".so")), output)
    (ROOT / "evidence" / "native_sdk_manifest.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chdir(ROOT)
    from setuptools import setup
    setup(name="ctp-native-local", version="6.7.13.1", packages=["ctp_native"],
          package_dir={"": "src"}, ext_modules=extensions,
          script_args=["build_ext", "--inplace"])


if __name__ == "__main__":
    main()
