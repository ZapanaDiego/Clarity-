import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import webbrowser
from pathlib import Path

from flask import Flask, jsonify, request

try:
    from pygdbmi.gdbcontroller import GdbController
except ImportError:  # pragma: no cover - exercised only when dependency is absent
    GdbController = None


base_dir = Path(__file__).resolve().parent
project_dir = base_dir.parent
app_dir = project_dir / "app"

app = Flask(__name__, static_folder=str(app_dir), static_url_path="")

MAX_STEPS = 500
NULL_VALUES = {"0x0", "0", "NULL", "nullptr"}


@app.route("/")
def index():
    """Sirve la aplicación de una sola página (SPA)."""
    return app.send_static_file("index.html")


@app.route("/api/compile_and_run", methods=["POST"])
def compile_and_run():
    """Compila C++ con símbolos de depuración y devuelve una traza real de GDB."""
    if GdbController is None:
        return jsonify(
            {
                "success": False,
                "stage": "dependency",
                "error": "Falta instalar pygdbmi. Ejecuta: pip install pygdbmi",
            }
        ), 500

    data = request.get_json(silent=True) or {}
    code = data.get("code", "")
    if not code.strip():
        return jsonify({"success": False, "stage": "input", "error": "No se recibió código C++."}), 400

    stages = []
    warning = None

    with tempfile.TemporaryDirectory(prefix="claritypp_") as temp_dir:
        temp_path = Path(temp_dir)
        source_path = temp_path / "temp.cpp"
        executable_path = temp_path / executable_name()
        source_path.write_text(code, encoding="utf-8")

        # --- Stage: Compilación ---
        t0 = time.monotonic()
        compile_result = subprocess.run(
            build_compile_command(source_path, executable_path),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        compile_ms = round((time.monotonic() - t0) * 1000)

        if compile_result.returncode != 0:
            stages.append({"stage": "compile", "status": "error", "ms": compile_ms})
            return jsonify(
                {
                    "success": False,
                    "stage": "compile",
                    "stages": stages,
                    "error": compile_result.stderr or compile_result.stdout,
                }
            ), 400

        stages.append({"stage": "compile", "status": "ok", "ms": compile_ms})

        # --- Stage: Depuración GDB ---
        try:
            t1 = time.monotonic()
            trace, was_truncated, total_steps = run_debugger(executable_path, source_path, code.splitlines())
            debug_ms = round((time.monotonic() - t1) * 1000)
            stages.append({"stage": "gdb_init", "status": "ok", "ms": round(debug_ms * 0.05)})
            stages.append({"stage": "trace", "status": "ok", "steps": total_steps, "ms": debug_ms})

            if was_truncated:
                warning = f"Se alcanzó el límite de {MAX_STEPS} pasos. La traza puede estar incompleta."

        except Exception as exc:  # Keep debugger failures visible to the UI.
            stages.append({"stage": "debug", "status": "error", "ms": 0})
            return jsonify({"success": False, "stage": "debug", "stages": stages, "error": str(exc)}), 500

    return jsonify({"success": True, "trace": trace, "stages": stages, "warning": warning})


def run_debugger(executable_path, source_path, source_lines):
    """Ejecuta GDB paso a paso y retorna (trace, was_truncated, total_steps)."""
    gdbmi = GdbController(command=build_gdb_command())
    trace = []
    known_heap_addresses = set()
    was_truncated = False
    prev_state = {}  # Delta tracking: estado previo de variables

    try:
        write_gdb(gdbmi, "-gdb-set pagination off")
        write_gdb(gdbmi, f"-file-exec-and-symbols {quote_mi_expr(native_path(executable_path))}")
        write_gdb(gdbmi, "-break-insert main")
        run_response = write_gdb(gdbmi, "-exec-run", timeout_sec=5)
        raise_on_gdb_error(run_response, "No se pudo iniciar el programa en GDB")

        stopped = find_stopped_record(run_response)
        if not stopped:
            stopped = wait_for_stop(gdbmi)
        if not stopped:
            raise RuntimeError("GDB no se detuvo en main. Revisa permisos de ptrace o el flujo del programa.")

        step = 1
        current_frame = extract_frame(stopped)
        while current_frame and step <= MAX_STEPS:
            if not is_user_source(current_frame, source_path):
                break

            line = int(current_frame.get("line", 0) or 0)
            code_line = get_code_line(source_lines, line)
            deleted_addresses = resolve_deleted_addresses(gdbmi, code_line)
            allocation_targets = parse_allocation_targets(code_line)

            next_response = write_gdb(gdbmi, "-exec-next", timeout_sec=5)
            raise_on_gdb_error(next_response, "No se pudo avanzar al siguiente paso")
            stopped = find_stopped_record(next_response) or wait_for_stop(gdbmi)
            reason = stopped.get("payload", {}).get("reason") if stopped else None
            if reason in {"exited-normally", "exited", "exited-signalled"}:
                break

            known_heap_addresses.difference_update(deleted_addresses)
            frame_state = capture_program_state(
                gdbmi,
                current_frame,
                source_lines,
                step,
                known_heap_addresses,
                line_allocates_heap=allocates_heap(code_line),
                allocation_targets=allocation_targets,
                prev_state=prev_state,
            )
            trace.append(frame_state)

            # Actualizar prev_state con el estado actual para delta tracking
            current_vars = {}
            for var in frame_state.get("stack", []):
                current_vars[var["name"]] = var.get("rawValue", var.get("value", ""))
            prev_state = current_vars

            current_frame = extract_frame(stopped)
            step += 1

        # Verificar si se truncó por límite de pasos
        if step > MAX_STEPS:
            was_truncated = True

    finally:
        try:
            write_gdb(gdbmi, "-gdb-exit", timeout_sec=1)
        except Exception:
            pass

    return trace, was_truncated, step - 1


def executable_name():
    return "temp.exe" if is_windows() else "temp"


def build_compile_command(source_path, executable_path):
    return ["g++", "-g", "-O0", str(source_path), "-o", str(executable_path)]


def build_gdb_command():
    gdb_binary = shutil.which("gdb.exe" if is_windows() else "gdb") or "gdb"
    command = [gdb_binary, "--quiet"]
    if is_windows():
        command.append("--interpreter=mi2")
    else:
        command.append("--interpreter=mi2")
    return command


def native_path(path):
    return str(Path(path).resolve())


def is_windows():
    return platform.system().lower().startswith("win")


def write_gdb(gdbmi, command, timeout_sec=2):
    return gdbmi.write(command, timeout_sec=timeout_sec)


def wait_for_stop(gdbmi, timeout_sec=5):
    response = gdbmi.get_gdb_response(timeout_sec=timeout_sec)
    return find_stopped_record(response)


def find_stopped_record(response):
    for record in response:
        if record.get("type") == "notify" and record.get("message") == "stopped":
            return record
    return None


def raise_on_gdb_error(response, prefix):
    for record in response:
        if record.get("type") == "result" and record.get("message") == "error":
            message = record.get("payload", {}).get("msg", "Error desconocido de GDB")
            raise RuntimeError(f"{prefix}: {message}")


def extract_frame(stopped_record):
    payload = stopped_record.get("payload", {})
    return payload.get("frame")


def is_user_source(frame, source_path):
    fullname = frame.get("fullname") or frame.get("file")
    return fullname and Path(fullname).resolve() == source_path.resolve()


def resolve_deleted_addresses(gdbmi, code_line):
    match = re.search(r"\bdelete(?:\s*\[\])?\s+(.+?);?\s*$", code_line)
    if not match:
        return set()

    expression = match.group(1).strip()
    if not expression:
        return set()

    address = normalize_address(evaluate(gdbmi, expression))
    return {address} if looks_like_address(address) and not is_null_pointer(address) else set()


def allocates_heap(code_line):
    return bool(re.search(r"\bnew\b", code_line))


def parse_allocation_targets(code_line):
    direct_names = set()
    field_names = set()

    for match in re.finditer(r"(?:^|[;{]\s*)(?:[\w:<>,\s*&*]+)?\b([A-Za-z_]\w*)\s*=\s*new\b", code_line):
        direct_names.add(match.group(1))

    for match in re.finditer(r"(?:->|\.)\s*([A-Za-z_]\w*)\s*=\s*new\b", code_line):
        field_names.add(match.group(1))

    return {"direct": direct_names, "fields": field_names}


def capture_program_state(
    gdbmi,
    frame,
    source_lines,
    step,
    known_heap_addresses,
    line_allocates_heap=False,
    allocation_targets=None,
    prev_state=None,
):
    line = int(frame.get("line", 0) or 0)
    stack = []
    heap_by_address = {}
    pointers = []
    allocation_targets = allocation_targets or {"direct": set(), "fields": set()}
    prev_state = prev_state or {}

    for local in list_locals(gdbmi):
        name = local.get("name")
        if not name:
            continue

        var_type = local.get("type", "unknown")
        value = local.get("value", "")
        address = evaluate(gdbmi, f"&{name}")

        pointer_state = classify_pointer(value, known_heap_addresses)

        # Delta tracking: marcar si la variable cambió respecto al paso anterior
        raw_val = value
        changed = name not in prev_state or prev_state.get(name) != raw_val

        stack_entry = {
            "name": name,
            "type": var_type,
            "value": format_pointer_value(value, pointer_state) if is_pointer_type(var_type) else value,
            "rawValue": value,
            "address": normalize_address(address),
            "isPointer": is_pointer_type(var_type),
            "pointsTo": normalize_address(value) if is_pointer_type(var_type) else None,
            "pointerState": pointer_state if is_pointer_type(var_type) else "value",
            "changed": changed,
        }

        if (
            stack_entry["isPointer"]
            and pointer_state == "untracked"
            and line_allocates_heap
            and name in allocation_targets["direct"]
        ):
            heap_block = inspect_heap_object(gdbmi, name, var_type, stack_entry["pointsTo"])
            if heap_block:
                known_heap_addresses.add(heap_block["address"])
                pointer_state = "valid"
                stack_entry["pointerState"] = pointer_state
                stack_entry["value"] = stack_entry["pointsTo"]

        stack.append(stack_entry)

        if stack_entry["isPointer"] and stack_entry["pointerState"] == "valid":
            heap_block = inspect_heap_object(gdbmi, name, var_type, stack_entry["pointsTo"])
            if heap_block:
                heap_by_address[heap_block["address"]] = heap_block
                pointers.append(
                    {
                        "from": stack_entry["address"],
                        "to": heap_block["address"],
                        "fromKind": "stack",
                        "fromName": name,
                    }
                )

    discover_heap_links(gdbmi, heap_by_address, pointers, known_heap_addresses, line_allocates_heap, allocation_targets)
    mark_heap_field_states(heap_by_address, known_heap_addresses)

    return {
        "step": step,
        "line": line,
        "code_line": get_code_line(source_lines, line),
        "stack": stack,
        "heap": list(heap_by_address.values()),
        "pointers": pointers,
    }


def list_locals(gdbmi):
    response = write_gdb(gdbmi, "-stack-list-locals --simple-values")
    for record in response:
        if record.get("type") == "result" and record.get("message") == "done":
            return record.get("payload", {}).get("locals", [])
    return []


def evaluate(gdbmi, expression):
    response = write_gdb(gdbmi, f"-data-evaluate-expression {quote_mi_expr(expression)}")
    for record in response:
        if record.get("type") == "result" and record.get("message") == "done":
            return record.get("payload", {}).get("value", "")
    return ""


def quote_mi_expr(expression):
    escaped = expression.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def inspect_heap_object(gdbmi, pointer_name, pointer_type, address):
    if is_null_pointer(address) or not looks_like_address(address):
        return None

    dereferenced_value = evaluate(gdbmi, f"*{pointer_name}")
    if not dereferenced_value:
        return None

    pointed_type = pointer_type.replace("*", "").strip() or pointer_type
    fields = parse_fields(dereferenced_value, default_pointer_type=pointed_type)

    return {
        "address": address,
        "type": pointed_type,
        "value": dereferenced_value,
        "fields": fields,
    }


def inspect_heap_address(gdbmi, address, field_type):
    if is_null_pointer(address) or not looks_like_address(address):
        return None

    clean_type = field_type.replace("*", "").strip()
    if not clean_type:
        return None

    value = evaluate(gdbmi, f"*({clean_type}*){address}")
    if not value:
        return None

    return {
        "address": address,
        "type": clean_type,
        "value": value,
        "fields": parse_fields(value, default_pointer_type=clean_type),
    }


def discover_heap_links(
    gdbmi,
    heap_by_address,
    pointers,
    known_heap_addresses,
    line_allocates_heap=False,
    allocation_targets=None,
):
    visited_links = set()
    changed = True
    allocation_targets = allocation_targets or {"direct": set(), "fields": set()}

    while changed:
        changed = False
        for block in list(heap_by_address.values()):
            for field in block.get("fields", []):
                target = normalize_address(field.get("value", ""))
                link_key = (block["address"], field["name"], target)
                if is_null_pointer(target) or not looks_like_address(target) or link_key in visited_links:
                    continue

                if target not in known_heap_addresses:
                    if not line_allocates_heap or field["name"] not in allocation_targets["fields"]:
                        continue
                    nested = inspect_heap_address(gdbmi, target, field.get("type", ""))
                    if not nested:
                        continue
                    known_heap_addresses.add(target)
                    heap_by_address[target] = nested
                    changed = True

                visited_links.add(link_key)
                pointers.append(
                    {
                        "from": f'{block["address"]}:{field["name"]}',
                        "to": target,
                        "fromKind": "heap",
                        "fromField": field["name"],
                    }
                )

                if target not in heap_by_address:
                    nested = inspect_heap_address(gdbmi, target, field.get("type", ""))
                    if nested:
                        heap_by_address[target] = nested
                        changed = True


def mark_heap_field_states(heap_by_address, known_heap_addresses):
    for block in heap_by_address.values():
        for field in block.get("fields", []):
            if not field.get("isPointer"):
                field["pointerState"] = "value"
                field["displayValue"] = field.get("value", "")
                continue

            target = normalize_address(field.get("value", ""))
            field["pointsTo"] = target
            field["pointerState"] = classify_pointer(target, known_heap_addresses)
            field["displayValue"] = format_pointer_value(target, field["pointerState"])


def parse_fields(value, default_pointer_type=""):
    if not value.startswith("{") or not value.endswith("}"):
        return []

    body = value[1:-1].strip()
    fields = []
    for part in split_top_level_fields(body):
        match = re.match(r"([A-Za-z_]\w*)\s*=\s*(.+)", part)
        if not match:
            continue

        field_name = match.group(1)
        field_value = match.group(2).strip()
        is_pointer = looks_like_address(field_value) or field_value in {"0x0", "0", "nullptr", "NULL"}
        fields.append(
            {
                "name": field_name,
                "value": field_value,
                "type": infer_field_type(field_name, field_value, default_pointer_type),
                "isPointer": is_pointer,
                "pointsTo": normalize_address(field_value) if is_pointer else None,
                "pointerState": "unknown" if is_pointer else "value",
                "displayValue": format_pointer_value(field_value, "unknown") if is_pointer else field_value,
            }
        )
    return fields


def split_top_level_fields(body):
    fields = []
    start = 0
    depth = 0
    for index, char in enumerate(body):
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            fields.append(body[start:index].strip())
            start = index + 1

    final = body[start:].strip()
    if final:
        fields.append(final)
    return fields


def infer_field_type(field_name, field_value, default_pointer_type=""):
    if looks_like_address(field_value) or field_value in {"0x0", "0"}:
        return f"{default_pointer_type or field_name}*"
    return "value"


def normalize_address(value):
    if not value:
        return ""
    match = re.search(r"0x[0-9a-fA-F]+", value)
    if match:
        return match.group(0)
    if value.strip() in {"0", "NULL", "nullptr"}:
        return "0x0"
    return value.strip()


def is_pointer_type(var_type):
    return "*" in (var_type or "")


def is_null_pointer(value):
    return not value or value in NULL_VALUES


def looks_like_address(value):
    return bool(re.fullmatch(r"0x[0-9a-fA-F]+", normalize_address(value)))


def classify_pointer(value, known_heap_addresses):
    address = normalize_address(value)
    if is_null_pointer(address):
        return "null"
    if address in known_heap_addresses:
        return "valid"
    if looks_like_address(address):
        return "untracked"
    return "uninitialized"


def format_pointer_value(value, pointer_state):
    if pointer_state == "null":
        return "NULL"
    if pointer_state in {"untracked", "uninitialized", "unknown"}:
        return "No inicializado"
    return normalize_address(value)


def get_code_line(source_lines, line):
    if 1 <= line <= len(source_lines):
        return source_lines[line - 1].strip()
    return ""


def open_browser():
    """Abre el navegador automáticamente al iniciar el servidor."""
    webbrowser.open("http://127.0.0.1:5000")


if __name__ == "__main__":
    threading.Timer(1.0, open_browser).start()
    print("Iniciando motor Clarity++ en http://127.0.0.1:5000 ...")
    app.run(port=5000, debug=False)
