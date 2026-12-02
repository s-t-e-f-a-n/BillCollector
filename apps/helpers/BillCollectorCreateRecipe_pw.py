import sys
import os
import re
import logging
import yaml
import argparse

from BillCollectorHelpers import *

logger = logging.getLogger(__name__)

# The -t path's login split reuses the shared phased-login builder and the
# recipe gate. The value-safe recorder (wired via -g) imports the daemon's
# deterministic trainer itself. The daemon package lives in the app directory
# (APP_DIR); make it importable. When it is not importable the helper degrades
# gracefully: the legacy -t translation still works (with a residual-
# credential scan) but without the login split or the daemon validation gate
# (a jsonschema fallback is used instead, with a warning).
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)
try:
    from billcollector.login_assembly import build_login_step
    from billcollector.recipes import validate_recipe
    _HAVE_DAEMON = True
except Exception:  # the daemon package is not importable in this environment
    _HAVE_DAEMON = False

# Credential fill values (the variable map's output): a run of these plus the
# submit is the login section (the shared login-split rule, step level for the
# -t path).
_CREDENTIAL_VALUES = frozenset({"{{USERNAME}}", "{{PASSWORD}}", "{{OTP}}"})

# --- YAML helper classes for double-quoted strings ---
class DoubleQuoted(str):
    pass

class CustomDumper(yaml.SafeDumper):
    pass

def represent_double_quoted(dumper, data):
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style='"')

CustomDumper.add_representer(DoubleQuoted, represent_double_quoted)

def wrap_str(s):
    # Ensure double quotes are preserved correctly without unnecessary escaping
    if s.startswith('"') and s.endswith('"'):
        return DoubleQuoted(s)  # Preserve the original format
    return DoubleQuoted(s.replace('\\"', '"'))  # Clean up extra escaping

def parse_kwargs(s):
    """Parse key=value pairs from a string, handling quoted strings and boolean values."""
    kwargs_list = []
    pattern = re.compile(r'(\w+)\s*=\s*("([^"]+)"|(\w+))')
    for m in pattern.finditer(s):
        key = m.group(1)
        value_raw = m.group(3) or m.group(4)
        if m.group(3):
            value = wrap_str(value_raw)
        elif value_raw.lower() in ["true", "false"]:
            value = value_raw.lower() == "true"
        elif value_raw.isdigit():
            value = int(value_raw)
        else:
            try:
                value = float(value_raw)
            except ValueError:
                value = value_raw
        kwargs_list.append({key: value})
    # If no key/value pairs but the string is entirely quoted, treat it as a single "value"
    if not kwargs_list and s.strip().startswith('"') and s.strip().endswith('"'):
        return [{"value": wrap_str(s.strip()[1:-1])}]
    return kwargs_list

def parse_method_arguments(arg_str, method_name, allowed_page_methods):
    """Parse method arguments from a string, handling quoted strings and key=value pairs."""
    arg_str = arg_str.strip()
    if not arg_str:
        return []
    parts = re.split(r',\s*(?=(?:[^"]*"[^"]*")*[^"]*$)', arg_str)
    arg_list = []
    # For the first part: if it's quoted, map it to the primary key; otherwise treat it as key=value.
    first = parts[0].strip()
    if first.startswith('"') and first.endswith('"'):
        key = allowed_page_methods.get(method_name, "value")
        arg_list.append({key: wrap_str(first[1:-1])})
    else:
        arg_list.extend(parse_kwargs(first))
    # Process the remaining parts as key/value pairs.
    for part in parts[1:]:
        part = part.strip()
        if part:
            arg_list.extend(parse_kwargs(part))
    return arg_list

# Global mapping for locator-like methods: determines the key for the primary argument.
allowed_page_methods = {
    "locator": "selector",
    "get_by_role": "role",
    "get_by_title": "text",
    "get_by_label": "text",
    "get_by_text": "text",
    "goto": "url",
    "click": "selector",
    "get_by_placeholder": "text",
    "get_by_test_id": "test_id", 
    "nth": "index"
}

def tokenize_chain(chain):
    """Tokenizer: Splits a dot-separated chain, but does not split on dots inside parentheses."""
    tokens = []
    current = ""
    paren_level = 0
    for ch in chain:
        if ch == '.' and paren_level == 0:
            if current:
                tokens.append(current)
                current = ""
        else:
            current += ch
            if ch == '(':
                paren_level += 1
            elif ch == ')':
                paren_level -= 1
    if current:
        tokens.append(current)
    return tokens

def parse_normal_line(stripped, step_number):
    """Parse a single Playwright line into a step dictionary."""

    # Remove any leading "await "
    if stripped.startswith("await "):
        stripped = stripped[len("await "):].strip()
    # Remove "page." prefix if present
    if stripped.startswith("page."):
        chain = stripped[len("page."):]
    else:
        chain = stripped
    chain = chain.rstrip(";")
    
    tokens = tokenize_chain(chain)
    methods = []
    
    for token in tokens:
        # Check if the token is a method call i.e., contains parentheses at the end.
        m = re.match(r'^(\w+)\(\s*(.*)\s*\)$', token)
        if m:
            name = m.group(1)
            arg_str = m.group(2).strip()
            method_dict = {"method": name}
            if arg_str:
                # Pass the original method name so the lookup works correctly.
                parsed_args = parse_method_arguments(arg_str, name, allowed_page_methods)
                if parsed_args:
                    method_dict["arguments"] = parsed_args
            methods.append(method_dict)
        else:
            # Otherwise, treat it as a property accessor or a no-argument method.
            methods.append({"method": token})
    
    return {
        "step": step_number,
        "description": "",
        "methods": methods
    }

def parse_playwright_script(file_content):
    """Main parser: Processes normal lines and nested expect_download blocks."""

    steps = []
    step_counter = 1
    lines = file_content.splitlines()
    i = 0
    
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        
        stripped = line.strip()
        if stripped.startswith("await "):
            stripped = stripped[len("await "):].strip()
        
        # Handle nested block: with page.expect_download() as ...
        if stripped.startswith("with page.expect_download(") or stripped.startswith("with page.expect_popup("):
            block = {
                "step": step_counter,
                "description": "",
                "methods": [{"method": "expect_download"}],
                "steps": []
            }
            step_counter += 1
            base_indent = len(line) - len(line.lstrip())
            i += 1
            
            # Process lines inside the nested block
            while i < len(lines):
                nested_line = lines[i]
                if not nested_line.strip():
                    i += 1
                    continue
                indent = len(nested_line) - len(nested_line.lstrip())
                if indent <= base_indent:
                    break
                nested_stripped = nested_line.strip()
                if nested_stripped.startswith("await "):
                    nested_stripped = nested_stripped[len("await "):].strip()
                if not nested_stripped.startswith("page."):
                    i += 1
                    continue
                
                nested_step = parse_normal_line(nested_stripped, step_counter)
                step_counter += 1
                block["steps"].append(nested_step)
                i += 1
            
            steps.append(block)
            continue
        
        # Process standard page.method lines.
        if stripped.startswith("page."):
            step = parse_normal_line(stripped, step_counter)
            step_counter += 1
            steps.append(step)
        
        i += 1
    
    return steps

def find_best_replacement(line: str):
    """Find the best VARIABLE_LABELS replacement based on keywords present in the full line."""
    lower_line = line.lower()
    for label, keywords in VARIABLE_LABELS.items():
        for keyword in keywords:
#            if keyword in lower_line:  # If any keyword appears in the line
            if re.search(rf"\b{re.escape(keyword)}\b", lower_line):
                return label  # Suggest the corresponding label
    return None  # No match found

def get_user_choice(argument, suggested_replacement):
    """Refined user interaction for selecting replacements."""
    print(f"Choose variable replacement for \"{argument}\":")

    # Ensure suggested replacement is not duplicated
    options = [label for label in VARIABLE_LABELS.keys()]
    
    for idx, option in enumerate(options, start=1):
        postfix = " (suggested)" if option == suggested_replacement else ""
        print(f" {idx}) {option}{postfix}")

    while True:
        try:
            # Modify input prompt based on whether suggested_replacement exists
            if suggested_replacement:
                prompt = f"\rYour choice [Press Enter for '{suggested_replacement}', CTRL-C to skip]: "
            else:
                prompt = "\rYour choice [CTRL-C to skip]: "
            sys.stdout.write(prompt)
            sys.stdout.flush()
            choice = input().strip()
            if suggested_replacement and choice == "":  # Enter confirms suggested replacement
                return suggested_replacement
            elif choice in map(str, range(1, len(options) + 1)):  # Valid numbered choice
                return options[int(choice) - 1]
            sys.stdout.write("\033[F")  # Move up one line
            sys.stdout.write("\033[K")  # Clear the entire line
            sys.stdout.flush()
        except KeyboardInterrupt:  # CTRL-C keeps the line unchanged
            print("\nSkipping modification.")
            return argument

def process_fill_methods(filename: str):
    """Process `.fill(...)` lines, suggest full-line based replacements, and update the file content.

    Returns True when the residual-credential scan is clean (no fill keeps a
    literal, non-variable value), False otherwise (including a read/write
    failure). A surviving literal aborts the translation: the code file is
    gitignored, but a credential must not survive the mapping."""
    if not os.path.exists(filename):
        logger.error(f"Error: File '{filename}' does not exist.")
        return False

    try:
        with open(filename, "r", encoding="utf-8") as file:
            lines = file.readlines()
    except Exception as e:
        logger.error(f"Error while reading the file: {e}")
        return False

    modified_lines = []

    # Define regex pattern inside the function
    fill_pattern = re.compile(r'\.fill\s*\(\s*(["\'])([^"\']+)\1\s*\)')

    for line in lines:
        modified_line = line
        match = fill_pattern.search(line)  # Search for `.fill(...)` in the line

        if match:
            argument = match.group(2)  # First argument inside `.fill(...)`
            if argument in VARIABLE_LABELS:
                # Already mapped (a previous run replaced the value): leave it
                # untouched so the translation stays idempotent on re-runs.
                pass
            else:
                suggested_replacement = find_best_replacement(line)

                print(f"\nFound security critical line: {line.strip()}")  # Display full line once
                replacement = get_user_choice(argument, suggested_replacement)

                # Replace only the `.fill(...)` argument in the line
                modified_line = modified_line.replace(f'"{argument}"', f'"{replacement}"').replace(f"'{argument}'", f"'{replacement}'")

        modified_lines.append(modified_line)

    # Write back to file with error handling
    try:
        with open(filename, "w", encoding="utf-8") as file:
            file.writelines(modified_lines)
        logger.info(f"Updated file '{filename}' successfully.")
    except Exception as e:
        logger.error(f"Error while saving the file: {e}")
        return False

    # Residual-credential scan: no fill may keep a literal (non-variable)
    # value after the mapping. Line numbers only - a surviving literal is a
    # credential and is never echoed back.
    try:
        with open(filename, "r", encoding="utf-8") as file:
            content = file.read()
    except Exception as e:
        logger.error(f"Error while re-reading the file: {e}")
        return False
    surviving = []
    for line_number, line in enumerate(content.splitlines(), start=1):
        match = fill_pattern.search(line)
        if match and match.group(2) not in VARIABLE_LABELS:
            surviving.append(line_number)
    if surviving:
        logger.error(
            "Residual-credential scan: %d fill line(s) still hold a literal "
            "value (line %s). The code file is gitignored, but a credential "
            "must not survive the mapping - fix or delete those lines and "
            "re-run the translation.",
            len(surviving), ", ".join(map(str, surviving[:10])))
        return False
    return True

def _step_terminal_method(step):
    """The method of a parsed step's terminal action, or None."""
    methods = step.get("methods") if isinstance(step, dict) else None
    if not isinstance(methods, list) or not methods:
        return None
    last = methods[-1]
    return last.get("method") if isinstance(last, dict) else None


def _step_fill_value(step):
    """The value argument of a terminal fill step, or None."""
    if _step_terminal_method(step) != "fill":
        return None
    for arg in step["methods"][-1].get("arguments", []):
        if isinstance(arg, dict) and "value" in arg:
            return arg["value"]
    return None


def _step_is_credential_fill(step):
    """A fill whose value is a mapped credential variable (the shared rule)."""
    return _step_fill_value(step) in _CREDENTIAL_VALUES


def _step_is_submit(step):
    """A step whose terminal action is a click or a key press."""
    return _step_terminal_method(step) in ("click", "press")


def _find_login_section_steps(steps):
    """The login section of a parsed step list, per the shared rule.

    The step-level mirror of the trainer's item rule: the section starts at
    the first credential fill and ends at the first click/press after the run
    of credential fills (that step is the submit). When no click/press
    follows, the last credential fill is the submit (terminal fill, input-
    triggered submission). Returns ``(start, end, preparations, submit)``
    (the section covers ``steps[start:end]``, the submit included) or None
    when the list holds no credential fill."""
    start = next((i for i, step in enumerate(steps)
                  if _step_is_credential_fill(step)), None)
    if start is None:
        return None
    end = start
    while end < len(steps) and _step_is_credential_fill(steps[end]):
        end += 1
    if end < len(steps) and _step_is_submit(steps[end]):
        return start, end + 1, steps[start:end], steps[end]
    return start, end, steps[start:end - 1], steps[end - 1]


def _renumber_steps(steps):
    """A copy of the step list with fresh sequential step numbers.

    The numbering is global and follows document order: each top-level step
    and each nested step (an ``expect_download`` block's inner steps, a login
    block's ``submit``) consumes one number, like the parser and the shipped
    recipes number them."""
    counter = {"n": 0}

    def next_number():
        counter["n"] += 1
        return counter["n"]

    def numbered(step):
        # The outer step consumes its number first (like the parser and the
        # trainer's wrapped steps); the nested steps and the submit follow in
        # document order.
        ordered = {"step": next_number()}
        for key, value in step.items():
            if key != "step":
                ordered[key] = value
        if "steps" in ordered:
            ordered["steps"] = [numbered(inner) for inner in ordered["steps"]]
        if "submit" in ordered:
            ordered["submit"] = numbered(ordered["submit"])
        return ordered

    return [numbered(step) for step in steps]


def _prompt_login_marker():
    """The post-login success marker for the -t login split (terminal).

    Returns the marker dict (``{"success": {...}}``) or None when the user
    skips it (Enter, Ctrl-C, EOF - the recipe keeps the flat legacy login
    steps). An invalid marker is re-prompted until valid or skipped."""
    from BillCollectorRecordRecipe_pw import parse_success_marker

    print("\nA credential login was found in the code file. To make this a "
          "protected (C7) recipe, give a post-login success marker: an "
          "element that is visible ONLY when logged in (e.g. the account "
          "menu / profile link). It must be absent on the logged-out login "
          "page.")
    print("  a CSS selector (recommended), e.g.  #account-menu")
    print("  or role + name, e.g.                role:link:Mein Account")
    print("  or press Enter to skip (the recipe keeps the flat legacy login steps)")
    while True:
        try:
            raw = input("success marker> ")
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        login, error = parse_success_marker(raw)
        if error is None:
            return login
        print(f"invalid marker: {error} - try again")


def _split_login_steps(steps, section, login):
    """Splice the assembled protected-login block into the parsed step list.

    ``section`` is ``(start, end, preparations, submit)``; the section's
    steps are replaced by the shared builder's login block and the whole list
    is renumbered (the block consumes step numbers like any other step). The
    builder self-validates the block: an unbuildable block is a reported
    error, never a written recipe (returns None)."""
    start, end, preparations, submit = section
    counter = {"n": 0}

    def step_number():
        counter["n"] += 1
        return counter["n"]

    try:
        login_step = build_login_step(
            step_number,
            success=login["success"],
            preparations=preparations,
            submit=submit,
            max_failures=login.get("max_failures"),
            timeout_ms=login.get("timeout_ms"),
            session_timeout_ms=login.get("session_timeout_ms"))
    except ValueError as error:
        logger.error("the login block does not validate: %s", error)
        return None
    merged = steps[:start] + [login_step] + steps[end:]
    return _renumber_steps(merged)


def playwright_python_to_yaml(service_name: str):
    """ Translates Playwright Python codegen code to a BillCollector recipe yaml.

    The translation runs the interactive fill mapping (credential values
    become the mapped variables) with the residual-credential scan, applies
    the shared login split when the file holds a credential login section and
    a success marker is given, and gates the result through the recipe
    validation before the YAML is written (a jsonschema fallback when the
    daemon package is not importable)."""

    code_file = os.path.join(RECIPES_PLAYWRIGHT_CODE_DIR, f"{service_name}.py")
    if not os.path.exists(code_file):
        logger.error(f"Error: Code file '{code_file}' does not exist.")
        sys.exit(1)

    if not process_fill_methods(code_file):
        sys.exit(1)

    output_file = f"{RECIPES_PLAYWRIGHT_PREFIX}{service_name}.yaml"
    output_file = os.path.join(RECIPES_PLAYWRIGHT_DIR, output_file)

    with open(code_file, "r", encoding="utf-8") as f:
        content = f.read()

    steps = parse_playwright_script(content)

    if _HAVE_DAEMON:
        section = _find_login_section_steps(steps)
        if section is not None:
            login = _prompt_login_marker()
            if login is not None:
                steps = _split_login_steps(steps, section, login)
                if steps is None:
                    sys.exit(1)
            else:
                logger.info("no success marker given - the recipe keeps the "
                            "flat (legacy) login steps")
    else:
        logger.warning("the daemon package is not importable here - the login "
                       "split and the daemon recipe gate are off (the "
                       "jsonschema fallback is used)")

    output_data = {
        "$schema": os.path.relpath(RECIPES_PLAYWRIGHT_SCHEMA_FILE, RECIPES_PLAYWRIGHT_DIR),
        "services": [
            {
                "serviceName": service_name,
                "description": "",
                "steps": steps
            }
        ]
    }

    text = yaml.dump(output_data, sort_keys=False, allow_unicode=True, Dumper=CustomDumper)

    if _HAVE_DAEMON:
        ok, error, _data = validate_recipe(text)
        if not ok:
            logger.error(f"Error: the generated recipe does not validate: {error}")
            sys.exit(1)
        with open(output_file, "w", encoding="utf-8") as f:
            f.write(text)
        logger.info(f"Recipe has been saved in '{output_file}'.")
    else:
        # CheckRecipe validates the written file against the schema; an
        # invalid result is removed again (a bad recipe must not stay in the
        # recipes directory).
        with open(output_file, "w", encoding="utf-8") as f:
            f.write(text)
        from BillCollectorCheckRecipe import CheckRecipe
        if CheckRecipe(output_file, RECIPES_PLAYWRIGHT_SCHEMA_FILE) is None:
            logger.error("Error: the generated recipe did not pass the "
                         "jsonschema check; the file was removed.")
            os.remove(output_file)
            sys.exit(1)
        logger.info(f"Recipe has been saved in '{output_file}'.")

if __name__ == "__main__":
    sys.stdout = sys.__stdout__
    setup_logging()

    if sys.gettrace():
        # Debugging
        logger.info("Executed in debugger. Debug mode enabled.")
        service = "kabeldeutschland"
        playwright_python_to_yaml(service)

    else:
        parser = argparse.ArgumentParser(description="Generates Python code from a web session and translates it to a BillCollector YAML recipe.")
                
        parser.add_argument("-g", action="store_true", help="Generate Playwright Python code from a URL.")
        parser.add_argument("-t", action="store_true", help="Translate Playwright Python code to a BillCollector YAML recipe.")
        parser.add_argument("-u", "--url", type=str, help="URL to generate Playwright Python code from.")
        parser.add_argument("-s", "--service", type=str, help="Service name for the code file and the recipe.")
        
        if len(sys.argv) == 1:
            parser.print_help()
            sys.exit(1)
        args = parser.parse_args()

        if args.g and not (args.url and args.service):
            logger.error("Error: -g requires both --url and --service arguments.")
            sys.exit(1)
        if args.t and not (args.service):
            logger.error("Error: -t requires --service argument.")
            sys.exit(1)
        if args.g and (args.url and args.service):
            # The value-safe headed recorder replaces the retired raw
            # ``playwright codegen`` subprocess (which wrote every fill value
            # to disk). The import is lazy so the legacy -t path stays
            # lightweight; the recorder degrades itself when the daemon
            # package (or Playwright) is not importable here.
            from BillCollectorRecordRecipe_pw import record_recipe
            record_recipe(args.url, args.service.lower())
        if args.t and (args.service):
            playwright_python_to_yaml(args.service.lower())
