"""Read named text files from model output and inspect them without executing them."""
import ast
import builtins
import re
import symtable
import sys
from importlib.machinery import PathFinder
from pathlib import PurePosixPath


def filename(value):
    if not isinstance(value, str) or not 0 < len(value) <= 180:
        return None
    value = value.replace("\\", "/")
    parts = value.split("/")
    for part in parts:
        if (not re.fullmatch(r"[\w. -]+", part) or part.startswith(".")
                or part.endswith((" ", ".")) or part.startswith(" ")
                or re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", part, re.I)):
            return None
    return value


def named_blocks(text, issues):
    lines = text.splitlines(keepends=True)
    heading = ""
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        fence = re.fullmatch(r"(`{3,}|~{3,})(.*)", line)
        if not fence:
            if line:
                heading = line
            continue
        marker, info = fence.groups()
        header = re.sub(r"^#{1,6}\s+", "", heading).strip("*` ")
        header = re.sub(r"^(?:file(?:name)?|path)\s*:\s*", "", header, flags=re.I).strip("*`: ")
        explicit = re.search(r"(?:^|\s)(?:file(?:name)?|path)=[\"']?([^\"']+?)[\"']?$", info)
        candidate = explicit[1].strip() if explicit else header
        named = explicit or heading.startswith(("#", "`", "**")) or re.search(r"[./]", candidate)
        name = filename(candidate) if named else None
        start = i
        while i < len(lines) and not re.fullmatch(re.escape(marker[0]) + "{"+str(len(marker))+",}", lines[i].strip()):
            i += 1
        if i == len(lines):
            issues.append("An unfinished code block was excluded from the ZIP.")
            break
        if name:
            content = "".join(lines[start:i])
            check = "Source file"
            if name.lower().endswith(".py"):
                try:
                    compile(content, name, "exec", dont_inherit=True)
                    check = "Python syntax passed"
                except (SyntaxError, ValueError) as exc:
                    check = f"Python syntax failed: {exc}"
            yield name, content, check
        else:
            issues.append("A code block without a usable filename was excluded from the ZIP.")
        heading = ""
        i += 1


def artifacts_from(text):
    return named_blocks(text, [])


def undefined_globals(content, name):
    table = symtable.symtable(content, name, "exec")
    defined = {s.get_name() for s in table.get_symbols() if s.is_assigned() or s.is_imported()}
    defined.update(vars(builtins))
    defined.update(("__file__", "__name__", "__package__", "__spec__", "__loader__", "__cached__",
                    "__annotations__", "__builtins__", "__class__", "__module__", "__qualname__"))
    unresolved = set()
    scopes = [table]
    while scopes:
        scope = scopes.pop()
        scopes.extend(scope.get_children())
        unresolved.update(s.get_name() for s in scope.get_symbols()
                          if s.is_global() and s.is_referenced() and s.get_name() not in defined)
    return unresolved


def sibling_import_repairs(files):
    """Resolve unambiguous calls to functions or classes in another root-level project module."""
    modules = {}
    exports = {}
    for row in files:
        path = PurePosixPath(row["name"])
        if (len(path.parts) != 1 or path.suffix != ".py" or not path.stem.isidentifier()
                or path.stem == "__init__" or path.stem in sys.stdlib_module_names):
            continue
        try:
            compile(row["content"], row["name"], "exec", dont_inherit=True)
            tree = ast.parse(row["content"])
        except (SyntaxError,ValueError):
            continue
        modules[path.stem] = (row,tree)
        for node in tree.body:
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
                exports.setdefault(node.name,set()).add(path.stem)
    for module,(row,tree) in modules.items():
        if not module.startswith("test"):
            continue
        if any(isinstance(n,ast.ImportFrom) and any(a.name=="*" for a in n.names) for n in ast.walk(tree)):
            continue
        called = {n.func.id for n in ast.walk(tree) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name)}
        lines = []
        for symbol in sorted(called & undefined_globals(row["content"],row["name"])):
            owners = {owner for owner in exports.get(symbol,set()) if owner != module and not owner.startswith("test")}
            if len(owners) == 1:
                owner = next(iter(owners))
                lines.append(f"from {owner} import {symbol}")
        if lines:
            start = next((n for n in tree.body if not (isinstance(n,ast.ImportFrom) and n.module=="__future__")
                          and not (isinstance(n,ast.Expr) and isinstance(n.value,ast.Constant)
                                   and isinstance(n.value.value,str))), None)
            if start is None or start.col_offset:
                continue
            index = min([start.lineno, *(d.lineno for d in getattr(start,"decorator_list",()))]) - 1
            original = row["content"].splitlines(keepends=True)
            original[index:index] = [line+"\n" for line in lines]
            updated = "".join(original)
            compile(updated,row["name"],"exec",dont_inherit=True)
            yield row["name"], updated, lines


def inspect_files(files):
    """Check absolute top-level imports against exported siblings and this interpreter."""
    paths = {PurePosixPath(row["name"]) for row in files}
    issues = []
    for row in files:
        name = row["name"]
        if not name.lower().endswith(".py"):
            continue
        if "syntax failed" in row["check_result"]:
            issues.append(f"{name}: {row['check_result']}")
            continue
        try:
            compile(row["content"], name, "exec", dont_inherit=True)
            tree = ast.parse(row["content"], filename=name)
        except (SyntaxError, ValueError) as exc:
            issues.append(f"{name}: {exc}")
            continue
        modules = set()
        star_import = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                modules.add(node.module.split(".")[0])
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                star_import = True
        if not star_import:
            for symbol in sorted(undefined_globals(row["content"], name)):
                issues.append(f"{name}: {symbol!r} is used without a visible definition or import.")
        for module in sorted(modules - sys.stdlib_module_names):
            local = any(path == base / (module + ".py") or base / module in path.parents
                        for path in paths for base in (PurePosixPath("."), PurePosixPath(name).parent))
            if not local and PathFinder.find_spec(module) is None:
                issues.append(f"{name} imports {module}, which is missing from the export and this Python environment.")
    return issues
