"""Command kinds from the program in command position, not from words anywhere in the line.

trace_kinds.kind() searches the whole command, so `find . -name Once.php` counts as running PHP and `cat Foo.java`
as a build. Here each stage of the shell line (split at && || ; | and newlines, heredoc bodies removed) is classified
by its program and first arguments, and the command takes the highest-priority stage kind:
submit > test > install > build > run > edit > git > explore > other.
"""
import re
import shlex

KINDS = ["submit", "test", "install", "build", "run", "edit", "git", "explore", "other"]
EXPLORE = {"cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "ag", "find", "ls", "tree", "wc", "awk", "nl", "less",
           "more", "file", "stat", "du", "pwd", "which", "diff", "cut", "sort", "uniq", "xargs", "sed", "echo", "printf",
           "readlink", "realpath", "basename", "dirname", "type", "whereis", "locate", "od", "hexdump", "xxd", "strings",
           "jq", "column", "true", "test", "[", "env", "printenv", "uname", "date", "id", "whoami", "df", "ps", "tr",
           "comm", "join", "paste", "fold", "rev", "md5sum", "sha256sum", "cmp", "man", "help"}
TEST_PROGS = {"pytest", "py.test", "tox", "nosetests", "phpunit", "pest", "paratest", "jest", "mocha", "vitest", "rspec",
              "ctest", "karma", "ava", "tap", "nyc", "c8", "minitest", "testrb", "go-test", "gotestsum", "cucumber"}
BUILD_PROGS = {"make", "gmake", "cmake", "ninja", "meson", "mvn", "mvnw", "gradle", "gradlew", "ant", "javac", "gcc",
               "g++", "cc", "c++", "clang", "clang++", "rustc", "tsc", "kotlinc", "scalac", "sbt", "bazel", "ld",
               "webpack", "rollup", "esbuild", "babel", "swc", "vite", "parcel", "zig"}
RUN_PROGS = {"python", "python2", "python3", "node", "nodejs", "ruby", "php", "java", "perl", "go", "cargo", "deno",
             "bun", "lua", "irb", "bash", "sh", "zsh", "dotnet", "Rscript", "julia", "micropython", "npx", "jshell",
             "kotlin", "scala", "groovy", "elixir", "erl", "swift", "tclsh", "expect", "bundle", "rake", "rails",
             "composer", "npm", "yarn", "pnpm", "pip", "pip3", "uv", "gem", "apt", "apt-get", "conda", "jruby"}
WRITES = (r"write_text|\.write\(|open\([^)]*,\s*['\"][wa]|writeFileSync|writeFile\(|File\.write|file_put_contents|"
          r"IO\.write|fwrite\(|\.replace\(.*\n?.*write")
WRAPPERS = {"sudo", "nohup", "nice", "time", "command", "exec", "stdbuf", "env", "xvfb-run", "unbuffer"}


def strip_heredocs(text):
    out, lines, i = [], text.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        m = re.search(r"<<-?\s*['\"]?([A-Za-z_][\w]*)['\"]?", line)
        i += 1
        if m:
            tag = m.group(1)
            while i < len(lines) and lines[i].strip() != tag:
                i += 1
            i += 1
    return "\n".join(out)


def stages(command):
    """Split at && || ; | and newlines outside quotes; heredoc bodies are dropped first."""
    text = strip_heredocs(command.replace("\\\n", " "))
    out, cur, quote, i = [], [], None, 0
    while i < len(text):
        ch = text[i]
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"' and i + 1 < len(text):
                cur.append(text[i + 1])
                i += 1
        elif ch in "'\"":
            quote = ch
            cur.append(ch)
        elif text.startswith("&&", i) or text.startswith("||", i):
            out.append("".join(cur))
            cur = []
            i += 1
        elif ch in ";|\n" or (ch == "&" and not text.startswith("&>", i) and (i == 0 or text[i - 1] not in "<>")):
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur))
    return [x.strip() for x in out if x.strip()]


def words_of(stage):
    try:
        words = shlex.split(stage, posix=True)
    except ValueError:
        words = stage.split()
    while words:
        w = words[0]
        if w in WRAPPERS or re.fullmatch(r"[A-Za-z_]\w*=.*", w) or w in ("{", "}", "!", "do", "then", "else", "if",
                                                                          "while", "for", "until", "elif"):
            words = words[1:]
        elif w == "timeout":
            words = [x for x in words[1:] if not x.startswith("-")][1:] if len(words) > 2 else []
        else:
            break
    return words


def stage_kind(stage):
    raw = stage
    words = words_of(stage)
    if not words:
        return "other"
    prog = words[0].split("/")[-1]
    args = words[1:]
    low = " ".join(words).lower()
    if "complete_task_and_submit" in low or prog == "submit":
        return "submit"
    first = args[0] if args else ""
    sub = next((a for a in args if not a.startswith("-")), "")
    # test runners, directly or through a build tool, interpreter or package manager
    if prog in TEST_PROGS or prog.startswith("pytest") or "phpunit" in low.split(" ")[0:3] or \
            (prog in ("go", "cargo") and sub in ("test", "nextest")) or \
            (prog in ("npm", "yarn", "pnpm", "npx", "bun") and re.search(r"\b(test|jest|mocha|vitest|karma|ava)\b", low)) or \
            (prog in ("mvn", "mvnw", "gradle", "gradlew", "ant", "sbt", "bazel") and re.search(r"test", low)) or \
            (prog in ("make", "gmake", "ninja") and re.search(r"\b(test|tests|check|unittest)\b", low)) or \
            (prog in ("bundle", "rake", "ruby", "rails") and re.search(r"\b(rspec|test|spec|minitest)\b", low) and
             not re.search(r"\.rb\b", low.split()[-1] if prog == "ruby" and len(words) == 2 else "")) or \
            (prog.startswith("python") and re.search(r"-m\s+(pytest|unittest|nose|tox)|runtests|manage\.py\s+test", low)) or \
            (prog in ("php",) and re.search(r"phpunit|pest|artisan test", low)) or \
            (prog in ("node", "npx") and re.search(r"jest|mocha|vitest|karma|test", " ".join(args[:2]).lower())) or \
            (prog in ("ctest",)) or re.search(r"(^|/)(run_?tests?|runtests)(\.\w+)?$", prog) or \
            (prog in ("bash", "sh") and re.search(r"test", first.lower())):
        return "test"
    if (prog in ("pip", "pip3", "uv", "conda", "gem", "apt", "apt-get", "apk", "yum", "brew") and
            sub in ("install", "add", "sync", "update", "upgrade")) or \
            (prog.startswith("python") and re.search(r"-m\s+pip\s+install", low)) or \
            (prog in ("npm", "pnpm", "yarn") and sub in ("install", "ci", "i", "add", "")) or \
            (prog == "bundle" and sub in ("install", "update", "add")) or \
            (prog == "composer" and sub in ("install", "require", "update", "dump-autoload")) or \
            (prog == "go" and sub in ("get", "mod", "install")) or (prog == "cargo" and sub in ("add", "fetch", "install", "update")):
        return "install"
    if prog in BUILD_PROGS or (prog == "cargo" and sub in ("build", "check", "clippy", "run", "b", "c", "r")) or \
            (prog == "go" and sub in ("build", "vet", "run", "generate")) or \
            (prog in ("npm", "yarn", "pnpm") and re.search(r"\b(build|compile|lint|tsc|prepare)\b", low)) or \
            (prog.startswith("python") and re.search(r"setup\.py\s+(build|develop|install)", low)):
        return "build"
    if prog in ("sed", "perl", "ruby") and any(re.fullmatch(r"-\w*i\w*|--in-place(=.*)?", a) for a in args[:3]):
        return "edit"
    edits = re.search(r"(^|\s)(sed|perl)\s+(-\w*i|--in-place)|^\s*(cat|echo|printf)\b[^|]*>\s*\S|\btee\b|^\s*(patch|"
                      r"apply_patch)\b|git\s+apply|str_replace|>\s*[\w/.-]+\.\w+\s*$", raw)
    if prog in RUN_PROGS or prog.startswith("python") or words[0].startswith("./") or \
            re.fullmatch(r"[\w.-]+\.(sh|py|rb|js|php|pl)", prog):
        inline = any(a in ("-c", "-e", "-r", "-") for a in args[:2]) or "<<" in raw
        if inline and re.search(WRITES, raw) and not re.search(r"\b(test|assert|spec)\b", raw.lower()):
            return "edit"
        if prog in ("bash", "sh") and not args:
            return "other"
        return "run"
    if edits:
        return "edit"
    if prog == "git":
        return "git"
    if prog in EXPLORE:
        return "explore"
    if prog in ("cd", "mkdir", "rm", "cp", "mv", "touch", "chmod", "ln", "export", "source", ".", "unset", "set",
                "sleep", "kill", "pkill", "wait", "trap", "exit", "return"):
        return "other"
    return "other"


def kind(command):
    found = {stage_kind(s) for s in stages(command)}
    # a heredoc that writes a file is an edit even when its stage starts with cat
    if re.search(r"(cat|tee)\s*(>|<<)", command) or re.search(r">\s*[\w/.-]+\s*<<", command):
        found.add("edit")
    return next((k for k in KINDS if k in found), "other")


def programs(command):
    """Programs in command position, in order."""
    return [w[0].split("/")[-1] for w in (words_of(s) for s in stages(command)) if w]
