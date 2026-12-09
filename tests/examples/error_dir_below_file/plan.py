#!/usr/bin/env python3
from stepup.core.api import run, static

static("sub", "amend_out.py")
run("echo a > sub/out.txt", shell=True, out="sub/out.txt")
run("echo b > sub/deeper/out.txt", shell=True, out="sub/deeper/out.txt")
run("echo c", workdir="sub/work/")
run("./amend_out.py", inp="amend_out.py")
