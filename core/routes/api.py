import os
import sys
import tempfile
import subprocess
import json
import logging
from pathlib import Path
from flask import Blueprint, jsonify, request

# Shield paths to avoid ModuleNotFoundError
project_root = Path(__file__).resolve().parent.parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from core.parser.instrumentor import CppInstrumentor

logger = logging.getLogger('clarity')
api_bp = Blueprint('api', __name__, url_prefix='/api')

@api_bp.route('/simulate', methods=['POST'])
def simulate():
    data = request.get_json()
    if not data or 'code' not in data:
        logger.warning("Simulate called with no code provided.")
        return jsonify({"error": "No code provided"}), 400
        
    code = data['code']
    logger.info("Starting simulation request.")
    
    try:
        instrumentor = CppInstrumentor()
        instrumented_code = instrumentor.instrument(code)
    except Exception as e:
        logger.exception("Failed to instrument code")
        return jsonify({"error": "Instrumentation failed", "details": str(e)}), 500
    
    # Setup temporary environment
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        source_file = tmp_path / "temp.cpp"
        source_file.write_text(instrumented_code)
        
        tracer_h_path = project_root / "core" / "parser" / "tracer.h"
        target_tracer_h = tmp_path / "tracer.h"
        
        if tracer_h_path.exists():
            target_tracer_h.write_text(tracer_h_path.read_text())
        else:
            logger.error(f"tracer.h not found at {tracer_h_path}")
            return jsonify({"error": "tracer.h not found on server."}), 500
        
        executable = tmp_path / "app.out"
        
        # Compile
        logger.debug(f"Compiling code in {tmpdir}")
        compile_result = subprocess.run(
            ['g++', str(source_file), '-o', str(executable), '-std=c++14', '-g'],
            capture_output=True, text=True
        )
        
        if compile_result.returncode != 0:
            logger.error(f"Compilation failed:\n{compile_result.stderr}")
            return jsonify({
                "error": "Compilation failed", 
                "details": compile_result.stderr,
                "original_code": code
            }), 400
            
        # Execute
        logger.debug("Running compiled binary")
        try:
            run_result = subprocess.run(
                [str(executable)],
                capture_output=True, text=True, timeout=5
            )
        except subprocess.TimeoutExpired:
            logger.error("Execution timed out (possible infinite loop)")
            return jsonify({"error": "Execution timed out", "details": "Infinite loop detected."}), 400
        
        output = run_result.stdout
        
        start_marker = "===CLARITY_TRACE_START==="
        end_marker = "===CLARITY_TRACE_END==="
        
        if start_marker in output and end_marker in output:
            json_str = output.split(start_marker)[1].split(end_marker)[0].strip()
            try:
                trace_data = json.loads(json_str)
                logger.info(f"Simulation successful. Generated {len(trace_data)} steps.")
                return jsonify({
                    "status": "success", 
                    "steps": trace_data,
                    "original_code": code
                })
            except json.JSONDecodeError as e:
                logger.error(f"Failed to parse trace JSON: {e}\nRaw JSON: {json_str[:200]}...")
                return jsonify({"error": "Failed to parse trace JSON", "details": str(e), "raw": json_str}), 500
        else:
            logger.error(f"Trace markers not found. Runtime error:\n{run_result.stderr}\nOutput:\n{output}")
            return jsonify({
                "error": "Trace markers not found. Potential runtime error.", 
                "output": output, 
                "stderr": run_result.stderr
            }), 500

@api_bp.route('/logs', methods=['GET'])
def get_logs():
    log_path = project_root / 'clarity.log'
    if log_path.exists():
        return jsonify({"status": "success", "logs": log_path.read_text()}), 200
    return jsonify({"status": "success", "logs": ""}), 200
