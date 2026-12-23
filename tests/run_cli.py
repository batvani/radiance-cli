"""Run the real command with a pretend graphics card, so the tests work on any computer."""
import importlib.machinery, importlib.util, os, sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))


def load():
    l = importlib.machinery.SourceFileLoader("radiance_cli", HERE + "/../radiance")
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("radiance_cli", l))
    l.exec_module(m)
    return m


if __name__ == "__main__":
    q = load()
    card = os.environ["FAKE_DIR"] + "/card"
    os.makedirs(card, exist_ok=True)
    for k, v in {"mem_info_vram_total": 17163091968, "mem_info_vis_vram_total": 17163091968,
                 "mem_info_vram_used": 2388631552, "current_link_width": 16}.items():
        with open(card + "/" + k, "w") as f:
            f.write(str(v))
    q.card = lambda: card
    q.meminfo = lambda key: int(31.2 * q.GIB)
    q.gid = lambda name: "105"
    q.setup.__defaults__ = (None, int(os.environ["FAKE_PORT"]), None)       # a free port instead of 8000
    try:
        q.main()
    except KeyboardInterrupt:
        sys.exit(130)
