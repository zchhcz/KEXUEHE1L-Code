"""`python -m ccp` 入口。对应原版 bin: dist/cli-node.js。"""

from ccp.cli import main

if __name__ == "__main__":
    import sys

    sys.exit(main())
