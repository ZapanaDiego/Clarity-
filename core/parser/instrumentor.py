import re
import os
import sys
from pathlib import Path

# Shield paths
project_root = Path(__file__).resolve().parent.parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

class CppInstrumentor:
    def __init__(self):
        # Match class/struct definitions
        self.class_pattern = re.compile(r'^\s*(?:class|struct)\s+(\w+)')
        # Match functions/methods
        self.func_pattern = re.compile(r'^\s*(?:[\w:]+\s+)+(\w+)\s*\([^)]*\)\s*\{', re.MULTILINE)
        
        # Match variable declarations (e.g., int a; Node* n = new Node();)
        self.var_decl_pattern = re.compile(r'^\s*(int|float|double|char|bool|[A-Z]\w*\*?)\s+([a-zA-Z_]\w*)\s*(?:=|;)')

    def instrument(self, source_code: str) -> str:
        lines = source_code.split('\n')
        instrumented_lines = ['#include "tracer.h"']
        
        in_function = False
        in_class = False
        current_class_name = ""
        current_func_name = ""
        brace_count = 0
        class_brace_count = 0
        
        for idx, line_content in enumerate(lines):
            line_num = idx + 1
            line = line_content.strip()
            
            # Skip empty lines or preprocessor directives
            if not line or line.startswith('//') or line.startswith('#'):
                instrumented_lines.append(line_content)
                continue
                
            # Detect Classes
            if not in_class and not in_function:
                match = self.class_pattern.search(line_content)
                if match:
                    in_class = True
                    current_class_name = match.group(1)
                    class_brace_count = line_content.count('{') - line_content.count('}')
                    instrumented_lines.append(line_content)
                    continue

            # Handle Class Scope
            if in_class and not in_function:
                class_brace_count += line_content.count('{') - line_content.count('}')
                if class_brace_count <= 0 and ('};' in line or '}' in line):
                    in_class = False
                    current_class_name = ""
                    instrumented_lines.append(line_content)
                    continue
                    
            # Detect Functions / Methods
            match = self.func_pattern.search(line_content + " {")
            if not in_function and match:
                current_func_name = match.group(1)
                in_function = True
                brace_count = line_content.count('{') - line_content.count('}')
                instrumented_lines.append(line_content)
                
                # Check if it is a constructor or a method
                if in_class:
                    instrumented_lines.append(f'    TRACE_METHOD_ENTRY("{current_class_name}::{current_func_name}", this);')
                else:
                    instrumented_lines.append(f'    TRACE_ENTRY("{current_func_name}");')
                continue

            # Inside Function/Method
            if in_function:
                brace_count += line_content.count('{') - line_content.count('}')
                
                # Exiting function scope
                if brace_count <= 0 and '}' in line:
                    if current_func_name == "main":
                        instrumented_lines.append(f'    TRACE_DUMP();')
                    instrumented_lines.append(f'    TRACE_EXIT();')
                    instrumented_lines.append(line_content)
                    in_function = False
                    current_func_name = ""
                    continue
                
                # Return statement
                if line.startswith('return ') or line == 'return;':
                    if current_func_name == "main":
                        instrumented_lines.append(f'    TRACE_DUMP();')
                    instrumented_lines.append(f'    TRACE_EXIT();')
                    instrumented_lines.append(line_content)
                    continue
                    
                # Inject line tracker for executable statements
                if line.endswith(';') or line.startswith('if') or line.startswith('for') or line.startswith('while'):
                    instrumented_lines.append(f'    TRACE_LINE({line_num});')
                    
                # Track allocations with 'new'
                if 'new ' in line:
                    alloc_match = re.search(r'([a-zA-Z_]\w*)\s*=\s*new\s+([a-zA-Z_]\w*)', line)
                    if alloc_match:
                        var_name = alloc_match.group(1)
                        class_alloc = alloc_match.group(2)
                        instrumented_lines.append(line_content)
                        instrumented_lines.append(f'    TRACE_HEAP_ALLOC("{class_alloc}", {var_name});')
                        continue

                # Track deallocations with 'delete'
                if 'delete ' in line:
                    del_match = re.search(r'delete\s+([a-zA-Z_]\w*)', line)
                    if del_match:
                        var_name = del_match.group(1)
                        instrumented_lines.append(f'    TRACE_HEAP_FREE({var_name});')
                    instrumented_lines.append(line_content)
                    continue

                # Variable Registrations
                var_match = self.var_decl_pattern.search(line_content)
                if var_match and not line.startswith('return'):
                    var_type = var_match.group(1)
                    var_name = var_match.group(2)
                    is_ptr = "true" if '*' in var_type else "false"
                    type_clean = var_type.replace('*', '').strip()
                    
                    instrumented_lines.append(line_content)
                    instrumented_lines.append(f'    TRACE_REGISTER_VAR("{var_name}", "{type_clean}", &{var_name}, {is_ptr});')
                    continue

            instrumented_lines.append(line_content)

        return '\n'.join(instrumented_lines)
