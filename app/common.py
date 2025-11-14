from pathlib import Path
import pathlib
import random
import time
import yaml
import sys


# ----------------------------
# Config file loading
# ----------------------------
ROOT_DIR = Path(__file__).parent.parent
CONFIG_PATH = ROOT_DIR / "config.yaml"
CONFIG_PATH = CONFIG_PATH.resolve()

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    user_cfg = yaml.safe_load(f)
def get_cfg(key, default=None):
    return user_cfg.get(key, default)

DEBUG = get_cfg("debug", False)

AMAZON_DOMAIN = get_cfg("amazon_domain", "amazon.de")

WORK_DIR = pathlib.Path(get_cfg("work_dir", ".work"))
WORK_DIR.mkdir(exist_ok=True)

PROFILE_DIR = pathlib.Path(get_cfg("profile_dir", WORK_DIR / "selenium_profile"))


def human_sleep(a=2, b=5):
    """
    Sleep for a random duration between `a` and `b` seconds to mimic human behavior."""
    
    sec = random.uniform(a, b)
    if DEBUG:
        print(f"Sleeping for {sec:.2f} seconds to avoid detection...")
        # Move the cursor up one line and to the beginning so the next print
        # starts at the beginning of the previous line.
        try:
            # ESC [ F moves cursor to previous line beginning
            sys.stdout.write('\x1b[F')
            sys.stdout.flush()
        except Exception:
            # Non-fatal if stdout doesn't support ANSI sequences
            pass
    time.sleep(sec)


def terminal_hyperlink(display_text: str, url: str) -> str:
    """
    Return an OSC-8 hyperlink sequence that most modern terminals will render
    as a clickable link with `display_text` while pointing to `url`.
    """
    OSC = "\x1b]"
    ST = "\x1b\\"
    return f"{OSC}8;;{url}{ST}{display_text}{OSC}8;;{ST}"
