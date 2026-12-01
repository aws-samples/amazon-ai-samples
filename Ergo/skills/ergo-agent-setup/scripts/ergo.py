# /// script
# requires-python = ">=3.9"
# dependencies = ["aws-bedrock-token-generator>=1.1", "boto3>=1.34"]
# ///
"""ergo.py: use the Amazon Ergo 1.0 model on Amazon Bedrock from Claude Code, Codex and OpenCode.

Run it with uv, which installs its two Python dependencies on the fly:

    uv run ergo.py <command> [options]

Commands
  credentials        Ask for AWS credentials in THIS terminal and save them as an AWS profile
                     (default profile name: ergo). Run it yourself; never paste keys into a chat.
  check              Create a short-term Bedrock API key and send one tiny request to Amazon Ergo 1.0.
  token              Create (or refresh) the short-term Bedrock API key file used by OpenCode.
  refresh            Make a new key, check it works, and say what to restart. Run this when an agent reports an
                     expired or invalid key. Uses the AWS profile and Region from earlier runs.
  configure <agent>  Write the agent's config for Amazon Ergo 1.0: codex | opencode | claude. Backs up files first.
                     Add --via-proxy (codex, opencode) to send it through the local proxy, which renews the key
                     by itself, so long sessions never stop on an expired key.
  codex [args...]    Start Codex on Amazon Ergo 1.0 with a new key.
  opencode [args...] Start the OpenCode CLI/TUI with a new key (the desktop app: run refresh, then reopen it).
  proxy              Run the local proxy (Claude Code, and agents configured --via-proxy). Leave it running.
  service <action>   install | uninstall | status: run the proxy in the background, starting at login.
  claude [args...]   Start Claude Code on Amazon Ergo 1.0 through the proxy.
  status             Show what is set up.

Common options (before the command): --profile NAME (AWS profile; default: the one used last time, else ergo
if it exists, else your default AWS credentials), --region REGION (default: the one used last time, else us-west-2).
Both are remembered in ~/.ergo/settings.json.

No long-term API key is needed: every key this tool makes is a short-term Bedrock API key derived from
your AWS credentials. It lasts up to 12 hours (less if your AWS credentials expire sooner).
Works on macOS, Linux and Windows.
"""
import argparse
import configparser
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# Amazon Ergo 1.0's Bedrock inference profile. global.* can be served in any commercial Region; use
# us.amazon.ergo-1.0 (ERGO_MODEL_ID) to keep requests in US Regions. The base ID amazon.ergo-1.0 can't be called.
MODEL = os.environ.get("ERGO_MODEL_ID", "global.amazon.ergo-1.0")
MODEL_NAME = "Amazon Ergo 1.0"
# Amazon Ergo 1.0 limits. Declared because none of the agents has built-in information about this model.
CONTEXT_WINDOW = 1000000   # prompt + output, tokens
MAX_OUTPUT = 128000        # the model's maximum (and default) output per response
OUTPUT_CAP = 32000         # what OpenCode and Claude Code ask for per response: the account quota reserves the full
                           # cap at the start of every request, so asking for 128,000 each time uses it up quickly
MIN_OUTPUT = 8192          # reasoning is always on and counts toward output; less can end before any answer text
REASONING_EFFORT = "medium"  # the model's default; low, medium, high, xhigh and max are accepted
DEFAULT_REGION = "us-west-2"
DEFAULT_PROFILE = "ergo"
STATE = Path.home() / ".ergo"
KEY_FILE = STATE / "bedrock-api-key"
KEY_META = STATE / "bedrock-api-key.json"
SETTINGS = STATE / "settings.json"   # the AWS profile and Region used last time (no secrets)
CODEX_ENV_KEY = "ERGO_BEDROCK_API_KEY"  # not AWS_BEARER_TOKEN_BEDROCK, so other Bedrock tools are unaffected
CODEX_PROVIDER = "ergo-bedrock"
CODEX_PROFILE = "ergo"
LOCAL_PROVIDER = "ergo-local"           # Codex/OpenCode provider that goes through the local proxy
PROXY_KEY_ENV = "ERGO_PROXY_KEY"         # the local proxy key, for Codex via the proxy
OPENCODE_PROVIDER = "bedrock-runtime"
LITELLM_SPEC = "litellm[proxy]==1.108.1"
TOKEN_GEN_SPEC = "aws-bedrock-token-generator>=1.1"  # lets the proxy make new keys by itself
PROXY_PORT = int(os.environ.get("ERGO_PROXY_PORT", "4747"))  # not 4000, which other local proxies often use
PROXY_HOST = "127.0.0.1"  # loopback only, on purpose: the proxy is for this machine and this user
IS_WINDOWS = os.name == "nt"


REGION_PATTERN = re.compile(r"[a-z]{2}(-[a-z]+)+-\d{1,2}")


def bedrock_base(region):
    """Amazon Bedrock Runtime's OpenAI-compatible endpoint (Responses and Chat Completions APIs)."""
    return "https://bedrock-runtime.%s.amazonaws.com/openai/v1" % region


def say(msg=""):
    print(msg, flush=True)


def die(msg, code=1):
    print("ERROR: " + msg, file=sys.stderr, flush=True)
    sys.exit(code)


def private_write(path, text):
    """Write a file only the current user can read (best effort on Windows)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(str(tmp), str(path))


def backup(path):
    path = Path(path)
    if path.exists():
        dest = path.with_name(path.name + ".bak-ergo-" + time.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(str(path), str(dest))
        return dest
    return None


# --------------------------------------------------------------------------- AWS credentials

def aws_credentials_file():
    return Path(os.environ.get("AWS_SHARED_CREDENTIALS_FILE") or (Path.home() / ".aws" / "credentials"))


def load_settings():
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def remember(profile, region):
    data = load_settings()
    if data.get("profile") != profile or data.get("region") != region:
        STATE.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps({"profile": profile, "region": region}, indent=2) + "\n", encoding="utf-8")


def resolve_profile(requested):
    """--profile wins; else the 'ergo' profile if it exists; else the default credential chain."""
    if requested:
        return requested
    remembered = load_settings().get("profile")
    if remembered:
        return remembered
    cp = configparser.ConfigParser()
    try:
        cp.read(str(aws_credentials_file()))
    except configparser.Error:
        return None
    if cp.has_section(DEFAULT_PROFILE):
        return DEFAULT_PROFILE
    cfg = configparser.ConfigParser()
    try:
        cfg.read(str(Path(os.environ.get("AWS_CONFIG_FILE") or (Path.home() / ".aws" / "config"))))
    except configparser.Error:
        return None
    return DEFAULT_PROFILE if cfg.has_section("profile " + DEFAULT_PROFILE) else None


def cmd_credentials(args):
    import getpass
    name = args.profile or DEFAULT_PROFILE
    say("Saving AWS credentials as the AWS profile '%s' in %s" % (name, aws_credentials_file()))
    say("Use credentials for an AWS account that has access to Amazon Ergo 1.0 in %s." % args.region)
    say("The secret is not shown while you type.\n")
    key_id = input("AWS access key ID: ").strip()
    secret = getpass.getpass("AWS secret access key: ").strip()
    token = getpass.getpass("AWS session token (press Enter if you don't have one): ").strip()
    if not key_id or not secret:
        die("access key ID and secret access key are both required")
    path = aws_credentials_file()
    cp = configparser.ConfigParser()
    if path.exists():
        cp.read(str(path))
        backup(path)
    if not cp.has_section(name):
        cp.add_section(name)
    cp.set(name, "aws_access_key_id", key_id)
    cp.set(name, "aws_secret_access_key", secret)
    if token:
        cp.set(name, "aws_session_token", token)
    elif cp.has_option(name, "aws_session_token"):
        cp.remove_option(name, "aws_session_token")
    import io
    buf = io.StringIO()
    cp.write(buf)
    private_write(path, buf.getvalue())
    say("\nSaved. Next: uv run ergo.py check")
    if token:
        say("These are temporary credentials: run this command again when they expire.")


def check_credentials_not_expired(profile):
    """Stop with a clear message if the AWS credentials have a known expiry that has passed.

    A Bedrock key made from expired temporary credentials is still created (signing is local), but every
    request with it fails with "The security token included in the request is expired".
    """
    try:
        import boto3
        creds = boto3.Session(profile_name=profile).get_credentials()
        if creds is None:
            return
        creds.get_frozen_credentials()  # lets SSO and other refreshable credentials renew themselves
        expiry = getattr(creds, "_expiry_time", None)
    except Exception:  # noqa: BLE001  (mint_key reports credential problems itself)
        return
    if expiry is not None:
        import datetime
        if expiry <= datetime.datetime.now(datetime.timezone.utc):
            die("your AWS credentials%s expired at %s. Refresh them (for SSO: `aws sso login`; for keys: new "
                "temporary keys via `uv run ergo.py credentials`), then try again."
                % (" for profile '%s'" % profile if profile else "", expiry.strftime("%Y-%m-%d %H:%M UTC")))


def mint_key(profile, region):
    """A short-term Bedrock API key (bearer token) from the AWS credentials."""
    if profile:
        os.environ["AWS_PROFILE"] = profile
    try:
        from aws_bedrock_token_generator import provide_token
    except ImportError:
        die("missing dependencies: run this script with uv (uv run ergo.py ...)")
    check_credentials_not_expired(profile)
    try:
        token = provide_token(region=region)
    except Exception as err:  # noqa: BLE001  (botocore raises several credential error types)
        name = type(err).__name__
        if "credential" in (name + str(err)).lower() or "ProfileNotFound" in name or "Token" in name:
            die("no usable AWS credentials%s (%s). Run `uv run ergo.py credentials` in your own terminal, "
                "or pass --profile with an AWS profile that works."
                % (" for profile '%s'" % profile if profile else "", name))
        die("could not create a Bedrock API key: %s: %s" % (name, err))
    remember(profile, region)  # only profiles and Regions that produced a key are remembered
    return token


def save_key(token, profile, region):
    private_write(KEY_FILE, token)
    private_write(KEY_META, json.dumps({"createdAt": time.time(), "profile": profile, "region": region}))


def key_age():
    try:
        meta = json.loads(KEY_META.read_text(encoding="utf-8"))
        return time.time() - float(meta.get("createdAt", 0))
    except (OSError, ValueError):
        return None


def ensure_fresh_key(profile, region, quiet=False):
    # Always make a new key: it costs nothing (signing is local), and a saved key stops working as soon as the
    # AWS credentials it came from expire, which for temporary credentials can be long before 12 hours.
    token = mint_key(profile, region)
    save_key(token, profile, region)
    if not quiet:
        say("Created a new short-term Bedrock API key (valid up to 12 hours, or until your AWS credentials expire): %s" % KEY_FILE)
    return token


def try_model(token, region):
    body = json.dumps({"model": MODEL, "max_completion_tokens": MIN_OUTPUT,
                       "messages": [{"role": "user", "content": "Reply with the single word OK."}]}).encode()
    req = urllib.request.Request(bedrock_base(region) + "/chat/completions", data=body, method="POST",
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except urllib.error.URLError as e:
        return 0, str(e.reason)


def explain(status, body, region):
    if status == 200:
        return "OK: Amazon Ergo 1.0 answered. This account can use the model."
    low = body.lower()
    if status == 0:
        return "Could not reach Amazon Bedrock (%s). Check the internet connection, proxy or firewall." % body
    if status == 400 and "model identifier is invalid" in low:
        return ("The model ID %s isn't available to this account in %s (400). Use global.amazon.ergo-1.0 or "
                "us.amazon.ergo-1.0 from a supported Region; if it still fails, the account isn't enabled for "
                "Amazon Ergo 1.0 yet. Keep using the model you have now." % (MODEL, region))
    if status == 401 or "unrecognizedclient" in low or "invalid_api_key" in low or "expired" in low:
        return ("The key was rejected (%s). The AWS credentials may have expired: refresh them, then run "
                "`uv run ergo.py token`." % status)
    if status == 403:
        return ("Access denied (403). The AWS identity needs bedrock:InvokeModel and "
                "bedrock:InvokeModelWithResponseStream on the Amazon Ergo 1.0 inference profiles "
                "(see references/aws-credentials.md). Ask the account's administrator to grant them.")
    if status == 429:
        return ("Throttled (429): the account's quota is used up for now. Try again later, or ask for a quota "
                "increase.")
    if status >= 500:
        return "Amazon Bedrock returned a server error (%s). Try again in a few minutes." % status
    return "Unexpected response (HTTP %s): %s" % (status, body[:300])


def cmd_check(args):
    profile = resolve_profile(args.profile)
    say("AWS profile: %s | region: %s | model: %s" % (profile or "(default credentials)", args.region, MODEL))
    token = mint_key(profile, args.region)
    status, body = try_model(token, args.region)
    say(explain(status, body, args.region))
    if status == 200:
        save_key(token, profile, args.region)
    sys.exit(0 if status == 200 else 2)


def cmd_token(args):
    profile = resolve_profile(args.profile)
    token = mint_key(profile, args.region)
    save_key(token, profile, args.region)
    say("Wrote a new short-term Bedrock API key to %s (valid up to 12 hours)." % KEY_FILE)
    say("Restart OpenCode (quit it fully) so it reads the new key. Codex via `ergo.py codex` picks it up itself.")


def cmd_refresh(args):
    """For agents: a new key, checked against the model, and what to restart."""
    profile = resolve_profile(args.profile)
    say("AWS profile: %s | region: %s" % (profile or "(default credentials)", args.region))
    token = mint_key(profile, args.region)
    status, body = try_model(token, args.region)
    if status != 200:
        die(explain(status, body, args.region))
    save_key(token, profile, args.region)
    say("New short-term Bedrock API key works and is saved to %s." % KEY_FILE)
    say("Now restart whichever agent reported the error:")
    say("  OpenCode desktop app: quit it completely and reopen it. OpenCode CLI: start it with `ergo.py opencode`.")
    say("  Codex: exit and start it again with `ergo.py codex` (it makes its own key).")
    say("  Claude Code, and agents set up with --via-proxy: nothing to do; the proxy renews its key by itself"
        "%s." % ("" if proxy_ok() else " (start it with `ergo.py proxy` or `ergo.py service install`)"))


def find_opencode():
    for name in ("opencode", "opencode-cli"):
        found = shutil.which(name)
        if found:
            return found
    for cand in (Path("/Applications/OpenCode.app/Contents/Resources/opencode-cli"),
                 Path.home() / "Applications/OpenCode.app/Contents/Resources/opencode-cli"):
        if cand.exists():
            return str(cand)
    return None


def cmd_opencode(args, rest):
    opencode = find_opencode()
    if not opencode:
        die("The OpenCode CLI isn't installed (no `opencode` on PATH). For the desktop app, run `ergo.py refresh` "
            "and reopen the app instead.")
    path = opencode_config_path()
    try:
        default = json.loads(path.read_text(encoding="utf-8")).get("model", "") if path.exists() else ""
    except ValueError:
        default = ""
    if default.startswith(LOCAL_PROVIDER + "/"):
        require_proxy()
    else:
        profile = resolve_profile(args.profile)
        save_key(mint_key(profile, args.region), profile, args.region)
    sys.exit(subprocess.call([opencode] + rest))


# --------------------------------------------------------------------------- Codex

def codex_home():
    return Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))


CODEX_PROVIDER_BLOCK = """
# Amazon Ergo 1.0 on Amazon Bedrock (added by ergo.py). The key comes from %(env)s, which
# `ergo.py codex` sets from a short-term Bedrock API key.
[model_providers.%(name)s]
name = "Amazon Bedrock (Amazon Ergo 1.0)"
base_url = "%(base)s"
env_key = "%(env)s"
wire_api = "responses"
"""

CODEX_PROFILE_BODY = """model_provider = "%(name)s"
model = "%(model)s"
model_context_window = %(window)d
model_reasoning_effort = "%(effort)s"
# Built-in server-side tools such as web search aren't supported by the model.
web_search = "disabled"
# Commands must reach the network (package installs, git, API calls).
sandbox_mode = "workspace-write"

[sandbox_workspace_write]
network_access = true
"""


def _run(cmd, **kw):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=120, **kw)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(cmd, 127, "", str(e))


def configure_codex(args):
    codex = shutil.which("codex")
    if not codex:
        die("Codex isn't installed (no `codex` on PATH). Install it, then run this again.")
    home = codex_home()
    home.mkdir(parents=True, exist_ok=True)
    cfg = home / "config.toml"
    text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
    via_proxy = getattr(args, "via_proxy", False)
    provider = LOCAL_PROVIDER if via_proxy else CODEX_PROVIDER
    if "[model_providers.%s]" % provider not in text:
        backup(cfg)
        block = CODEX_PROVIDER_BLOCK % {"name": provider, "env": PROXY_KEY_ENV if via_proxy else CODEX_ENV_KEY,
                                        "base": proxy_base() + "/v1" if via_proxy else bedrock_base(args.region)}
        if via_proxy:
            block = block.replace("Amazon Ergo 1.0 on Amazon Bedrock (added by ergo.py).",
                                  "Amazon Ergo 1.0 through the local proxy (added by ergo.py --via-proxy).")
            block = block.replace('name = "Amazon Bedrock (Amazon Ergo 1.0)"', 'name = "Amazon Ergo 1.0 (local proxy)"')
        text = text.rstrip() + "\n" + block
        cfg.write_text(text, encoding="utf-8")
        say("Added the %s provider to %s" % (provider, cfg))
    body = CODEX_PROFILE_BODY % {"name": provider, "model": MODEL, "window": CONTEXT_WINDOW,
                                 "effort": REASONING_EFFORT}
    # Newer Codex reads a profile from <CODEX_HOME>/<name>.config.toml; older Codex reads [profiles.<name>]
    # in config.toml. Try the new format first and fall back if this Codex rejects it.
    prof = home / ("%s.config.toml" % CODEX_PROFILE)
    legacy = "[profiles.%s]" % CODEX_PROFILE
    if legacy not in text:
        backup(prof)
        prof.write_text("# Codex profile for Amazon Ergo 1.0 (written by ergo.py). Use: ergo.py codex\n" + body,
                        encoding="utf-8")
        env = dict(os.environ, **{CODEX_ENV_KEY: "check", PROXY_KEY_ENV: "check"})
        r = _run([codex, "--profile", CODEX_PROFILE, "mcp", "list"], env=env)
        if r.returncode == 0:
            say("Wrote the Codex profile %s%s" % (prof, " (through the local proxy)" if via_proxy else ""))
            if via_proxy:
                say("Keep the proxy running: `ergo.py proxy` in a terminal, or `ergo.py service install` once.")
            return
        say("This Codex didn't accept %s (%s); using a [profiles.%s] table instead."
            % (prof.name, (r.stderr or r.stdout).strip().splitlines()[-1:] or "", CODEX_PROFILE))
        prof.unlink()
    if legacy not in text:
        backup(cfg)
        table = "\n[profiles.%s]\n" % CODEX_PROFILE + body.replace("[sandbox_workspace_write]",
                                                                   "[profiles.%s.sandbox_workspace_write]" % CODEX_PROFILE)
        cfg.write_text(text.rstrip() + "\n" + table, encoding="utf-8")
    env = dict(os.environ, **{CODEX_ENV_KEY: "check", PROXY_KEY_ENV: "check"})
    r = _run([codex, "--profile", CODEX_PROFILE, "mcp", "list"], env=env)
    if r.returncode != 0:
        die("Codex rejected the configuration: %s" % (r.stderr or r.stdout).strip()[-400:])
    say("Wrote the [profiles.%s] table in %s" % (CODEX_PROFILE, cfg))


def cmd_codex(args, rest):
    codex = shutil.which("codex")
    if not codex:
        die("Codex isn't installed (no `codex` on PATH).")
    if codex_uses_proxy():
        require_proxy()
        env = dict(os.environ, **{PROXY_KEY_ENV: proxy_key()})
    else:
        token = ensure_fresh_key(resolve_profile(args.profile), args.region)
        env = dict(os.environ, **{CODEX_ENV_KEY: token})
    sys.exit(subprocess.call([codex, "--profile", CODEX_PROFILE] + rest, env=env))


def codex_uses_proxy():
    home = codex_home()
    prof = home / ("%s.config.toml" % CODEX_PROFILE)
    if prof.exists():
        text = prof.read_text(encoding="utf-8")
    else:
        cfg = home / "config.toml"
        text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
        start = text.find("[profiles.%s]" % CODEX_PROFILE)
        text = text[start:] if start >= 0 else ""
    return 'model_provider = "%s"' % LOCAL_PROVIDER in text


# --------------------------------------------------------------------------- OpenCode

def opencode_config_path():
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "opencode"
    for name in ("opencode.json", "opencode.jsonc"):
        if (base / name).exists():
            return base / name
    return base / "opencode.json"


def configure_opencode(args):
    path = opencode_config_path()
    data = {"$schema": "https://opencode.ai/config.json"}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            die("%s has comments or isn't plain JSON; add the provider by hand (see references/opencode.md)." % path)
    backup(path)
    via_proxy = getattr(args, "via_proxy", False)
    provider = LOCAL_PROVIDER if via_proxy else OPENCODE_PROVIDER
    if via_proxy:
        proxy_key()   # make sure the local proxy key exists
    # Absolute paths: OpenCode's background service may not expand ~.
    key_ref = "{file:%s}" % (PROXY_KEY_FILE if via_proxy else KEY_FILE).as_posix()
    data.setdefault("provider", {})[provider] = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "Amazon Ergo 1.0 (local proxy)" if via_proxy else "Amazon Bedrock (Amazon Ergo 1.0)",
        "options": {"baseURL": proxy_base() + "/v1" if via_proxy else bedrock_base(args.region), "apiKey": key_ref},
        # Amazon Ergo 1.0 is text-only: without this, an image in the chat makes every later message fail.
        "models": {MODEL: {"name": MODEL_NAME, "attachment": False,
                           "modalities": {"input": ["text"], "output": ["text"]},
                           "limit": {"context": CONTEXT_WINDOW, "output": OUTPUT_CAP},
                           "options": {"reasoningEffort": REASONING_EFFORT}}},
    }
    if args.make_default:
        data["model"] = "%s/%s" % (provider, MODEL)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    say("Updated %s (model %s/%s%s)." % (path, provider, MODEL, ", now the default" if args.make_default else ""))
    if via_proxy:
        say("Keep the proxy running: `ergo.py proxy` in a terminal, or `ergo.py service install` once.")
    elif not KEY_FILE.exists():
        say("Create the key OpenCode reads with: uv run ergo.py token")
    say("Quit OpenCode completely and reopen it so its background service loads the change.")


# --------------------------------------------------------------------------- Claude Code (LiteLLM proxy)

CLAUDE_DIR = STATE / "proxy"   # proxy config, hook, local key and Claude Code settings
PROXY_KEY_FILE = CLAUDE_DIR / "proxy-key"
HOOKS_SRC = Path(__file__).resolve().parent / "ergo_litellm_hooks.py"

LITELLM_CONFIG = """model_list:
  - model_name: %(model)s
    litellm_params:
      model: openai/%(model)s
      api_base: os.environ/ERGO_BEDROCK_BASE_URL
      api_key: os.environ/ERGO_BEDROCK_TOKEN
      extra_body:
        reasoning:
          effort: %(effort)s       # pinned here: LiteLLM drops reasoning_effort on the Responses route

litellm_settings:
  drop_params: true
  turn_off_message_logging: true   # never log prompts or responses
  callbacks: ergo_litellm_hooks.proxy_handler_instance

general_settings:
  master_key: os.environ/LITELLM_MASTER_KEY
"""


def proxy_key():
    path = PROXY_KEY_FILE
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        import secrets
        private_write(path, "sk-" + secrets.token_hex(24))
    return path.read_text(encoding="utf-8").strip()


def cmd_proxy(args):
    uvx = shutil.which("uvx")
    if not uvx:
        die("uvx (part of uv) isn't on PATH. Install uv first (see references/aws-credentials.md).")
    CLAUDE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(HOOKS_SRC), str(CLAUDE_DIR / "ergo_litellm_hooks.py"))
    (CLAUDE_DIR / "litellm.yaml").write_text(LITELLM_CONFIG % {"model": MODEL, "effort": REASONING_EFFORT}, encoding="utf-8")
    profile = resolve_profile(args.profile)
    token = mint_key(profile, args.region)   # also proves the AWS credentials work before the proxy starts
    env = dict(os.environ, ERGO_BEDROCK_BASE_URL=bedrock_base(args.region), ERGO_BEDROCK_TOKEN=token,
               ERGO_REGION=args.region, LITELLM_MASTER_KEY=proxy_key(),
               # Smallest surface: no admin UI, no API docs pages, no outbound fetch of LiteLLM's price list.
               DISABLE_ADMIN_UI="True", NO_DOCS="True", NO_REDOC="True", LITELLM_LOCAL_MODEL_COST_MAP="True",
               PYTHONPATH=str(CLAUDE_DIR) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    if profile:
        env["AWS_PROFILE"] = profile
    say("Starting the Amazon Ergo 1.0 proxy on %s (this machine only; Ctrl+C stops it)." % proxy_base())
    say("It makes a new short-term Bedrock key by itself every 30 minutes, so sessions don't stop on an expired key.")
    sys.exit(subprocess.call([uvx, "--from", LITELLM_SPEC, "--with", TOKEN_GEN_SPEC, "litellm",
                              "--config", str(CLAUDE_DIR / "litellm.yaml"),
                              "--host", PROXY_HOST, "--port", str(PROXY_PORT)], env=env, cwd=str(CLAUDE_DIR)))


def proxy_base():
    return "http://%s:%d" % (PROXY_HOST, PROXY_PORT)


def proxy_ok():
    """True only if OUR proxy is answering: it must accept our local key and serve the Amazon Ergo 1.0 model."""
    if not PROXY_KEY_FILE.exists():
        return False
    req = urllib.request.Request(proxy_base() + "/v1/models", headers={"Authorization": "Bearer " + proxy_key()})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            ids = [m.get("id") for m in json.loads(r.read().decode("utf-8")).get("data", [])]
            return MODEL in ids
    except (urllib.error.URLError, OSError, ValueError):
        return False


def require_proxy():
    if not proxy_ok():
        die("The Amazon Ergo 1.0 proxy isn't running on %s. Start it with `uv run ergo.py proxy` (leave it open), "
            "or once: `uv run ergo.py service install`." % proxy_base())


def claude_settings():
    base = proxy_base()
    return {
        "env": {
            "CLAUDE_CODE_USE_BEDROCK": "0",
            "ANTHROPIC_BASE_URL": base,
            "ANTHROPIC_AUTH_TOKEN": proxy_key(),
            "ANTHROPIC_MODEL": MODEL,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": MODEL,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": MODEL,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": MODEL,
            "CLAUDE_CODE_SUBAGENT_MODEL": MODEL,
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(CONTEXT_WINDOW),
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(OUTPUT_CAP),
            "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME": MODEL_NAME,
            "ANTHROPIC_DEFAULT_SONNET_MODEL_NAME": MODEL_NAME,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME": MODEL_NAME,
        },
        "model": MODEL,
        "availableModels": [MODEL],
        "fallbackModel": [],  # never fall back to a Claude model the proxy can't serve
    }


def configure_claude(args):
    path = CLAUDE_DIR / "claude-settings.json"
    private_write(path, json.dumps(claude_settings(), indent=2) + "\n")
    say("Wrote %s (holds the local proxy key)." % path)
    say("Start the proxy with `uv run ergo.py proxy`, then Claude Code with `uv run ergo.py claude`.")
    say("Your normal `claude` command keeps its usual setup.")


def cmd_claude(args, rest):
    claude = shutil.which("claude")
    if not claude:
        die("Claude Code isn't installed (no `claude` on PATH).")
    require_proxy()
    path = CLAUDE_DIR / "claude-settings.json"
    private_write(path, json.dumps(claude_settings(), indent=2) + "\n")
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CODE_USE_BEDROCK", "AWS_BEARER_TOKEN_BEDROCK", "ANTHROPIC_API_KEY")}
    env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(CONTEXT_WINDOW)  # read at startup, before settings load
    sys.exit(subprocess.call([claude, "--settings", str(path)] + rest, env=env))


# --------------------------------------------------------------------------- status / main

def cmd_status(args):
    profile = resolve_profile(args.profile)
    age = key_age()
    say("AWS profile: %s | region: %s | model: %s" % (profile or "(default credentials)", args.region, MODEL))
    say("Bedrock key file: %s" % (("%s, %.1f h old%s" % (KEY_FILE, age / 3600, " (expired: run refresh)"
                                                        if age > 12 * 3600 else ""))
                                  if KEY_FILE.exists() and age is not None else "none yet"))
    say("Proxy: %s on %s; background service: %s" % ("running" if proxy_ok() else "not running", proxy_base(),
                                                     service_state()))
    cfg = codex_home() / "config.toml"
    if shutil.which("codex") and cfg.exists() and "ergo" in cfg.read_text(encoding="utf-8"):
        say("Codex: configured (%s)" % ("through the proxy" if codex_uses_proxy() else "direct"))
    else:
        say("Codex: %s" % ("installed, not configured" if shutil.which("codex") else "not installed"))
    oc = opencode_config_path()
    text = oc.read_text(encoding="utf-8") if oc.exists() else ""
    modes = [m for m, prov in (("direct", '"%s"' % OPENCODE_PROVIDER), ("through the proxy", '"%s"' % LOCAL_PROVIDER))
             if prov in text]
    say("OpenCode: %s" % (("configured (%s)" % " and ".join(modes)) if modes else "not configured"))
    say("Claude Code: %s" % ("installed" if shutil.which("claude") else "not installed"))


# --------------------------------------------------------------------------- background service

SERVICE_LABEL = "dev.ergo-agent-setup.proxy"


def _service_command(args):
    uv = shutil.which("uv")
    if not uv:
        die("uv isn't on PATH. Install uv first.")
    cmd = [uv, "run", "-q", str(Path(__file__).resolve())]
    profile = resolve_profile(args.profile)
    if profile:
        cmd += ["--profile", profile]
    return cmd + ["--region", args.region, "proxy"]


def _service_paths():
    if sys.platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / (SERVICE_LABEL + ".plist")
    if IS_WINDOWS:
        return None
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "systemd" / "user" / "ergo-proxy.service"


def service_state():
    if sys.platform == "darwin":
        r = _run(["launchctl", "print", "gui/%d/%s" % (os.getuid(), SERVICE_LABEL)])
        return "installed" if r.returncode == 0 else "not installed"
    if IS_WINDOWS:
        r = _run(["schtasks", "/Query", "/TN", "ErgoProxy"])
        return "installed" if r.returncode == 0 else "not installed"
    r = _run(["systemctl", "--user", "is-enabled", "ergo-proxy.service"])
    return "installed" if r.returncode == 0 else "not installed"


def cmd_service(args):
    log = CLAUDE_DIR / "proxy.log"   # request lines only: message logging is off
    CLAUDE_DIR.mkdir(parents=True, exist_ok=True)
    if args.action == "status":
        say("Background service: %s; proxy %s" % (service_state(), "running" if proxy_ok() else "not running"))
        return
    if sys.platform == "darwin":
        plist = _service_paths()
        domain = "gui/%d" % os.getuid()
        _run(["launchctl", "bootout", "%s/%s" % (domain, SERVICE_LABEL)])
        if args.action == "uninstall":
            if plist.exists():
                plist.unlink()
            say("Removed the background service.")
            return
        import plistlib
        plist.parent.mkdir(parents=True, exist_ok=True)
        if not log.exists():
            private_write(log, "")
        with open(plist, "wb") as f:
            plistlib.dump({"Label": SERVICE_LABEL, "ProgramArguments": _service_command(args),
                           "EnvironmentVariables": {"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                           "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 30,
                           "StandardOutPath": str(log), "StandardErrorPath": str(log)}, f)
        r = _run(["launchctl", "bootstrap", domain, str(plist)])
        if r.returncode != 0:
            die("launchctl couldn't start the service: %s" % (r.stderr or r.stdout).strip())
    elif IS_WINDOWS:
        if args.action == "uninstall":
            _run(["schtasks", "/End", "/TN", "ErgoProxy"])
            _run(["schtasks", "/Delete", "/TN", "ErgoProxy", "/F"])
            say("Removed the background service.")
            return
        tr = subprocess.list2cmdline(_service_command(args))
        r = _run(["schtasks", "/Create", "/F", "/SC", "ONLOGON", "/RL", "LIMITED", "/TN", "ErgoProxy", "/TR", tr])
        if r.returncode != 0:
            die("schtasks couldn't create the task: %s" % (r.stderr or r.stdout).strip())
        _run(["schtasks", "/Run", "/TN", "ErgoProxy"])
    else:
        unit = _service_paths()
        if args.action == "uninstall":
            _run(["systemctl", "--user", "disable", "--now", "ergo-proxy.service"])
            if unit.exists():
                unit.unlink()
            say("Removed the background service.")
            return
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text("[Unit]\nDescription=Amazon Ergo 1.0 local proxy (ergo-agent-setup)\n\n[Service]\n"
                        "ExecStart=%s\nRestart=on-failure\nRestartSec=30\nEnvironment=PATH=%s\n\n[Install]\n"
                        "WantedBy=default.target\n" % (subprocess.list2cmdline(_service_command(args)),
                                                        os.environ.get("PATH", "/usr/bin:/bin")), encoding="utf-8")
        r = _run(["systemctl", "--user", "enable", "--now", "ergo-proxy.service"])
        if r.returncode != 0:
            die("systemctl couldn't start the service: %s" % (r.stderr or r.stdout).strip())
    say("Installed the background service: the proxy now starts at login and restarts if it stops.")
    say("It listens on %s only (this machine), and needs the AWS profile %s to stay valid."
        % (proxy_base(), resolve_profile(args.profile) or "(default credentials)"))
    say("Remove it any time with: uv run ergo.py service uninstall")


def main():
    p = argparse.ArgumentParser(description="Amazon Ergo 1.0 for Claude Code, Codex and OpenCode")
    p.add_argument("--profile", help="AWS profile to use")
    p.add_argument("--region", help="AWS Region to call from (default: last used, else %s)" % DEFAULT_REGION)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("credentials")
    sub.add_parser("check")
    sub.add_parser("token")
    sub.add_parser("refresh")
    c = sub.add_parser("configure")
    c.add_argument("agent", choices=["codex", "opencode", "claude"])
    c.add_argument("--make-default", action="store_true", help="OpenCode: make Amazon Ergo 1.0 the default model")
    c.add_argument("--via-proxy", action="store_true",
                   help="codex, opencode: go through the local proxy, which renews the key by itself")
    sv = sub.add_parser("service")
    sv.add_argument("action", choices=["install", "uninstall", "status"])
    sub.add_parser("proxy")
    sub.add_parser("status")
    sub.add_parser("codex", add_help=False)
    sub.add_parser("claude", add_help=False)
    sub.add_parser("opencode", add_help=False)
    args, rest = p.parse_known_args()
    args.region = args.region or os.environ.get("ERGO_REGION") or load_settings().get("region") or DEFAULT_REGION
    # The Region goes into the Bedrock hostname that receives the key, so it must look like one
    if not REGION_PATTERN.fullmatch(args.region):
        die("%r isn't an AWS Region name (for example us-west-2)." % args.region)
    if args.cmd in ("codex", "claude", "opencode"):
        return {"codex": cmd_codex, "claude": cmd_claude, "opencode": cmd_opencode}[args.cmd](args, rest)
    if rest:
        p.error("unrecognized arguments: %s" % " ".join(rest))
    if args.cmd == "configure":
        return {"codex": configure_codex, "opencode": configure_opencode, "claude": configure_claude}[args.agent](args)
    return {"credentials": cmd_credentials, "check": cmd_check, "token": cmd_token, "refresh": cmd_refresh, "proxy": cmd_proxy, "service": cmd_service,
            "status": cmd_status}[args.cmd](args)


if __name__ == "__main__":
    main()
