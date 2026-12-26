"""完成したアプリの起動を確かめるための、空のディスクを作る。 python installer/make_sample.py smoke.d88"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from d98core import images
from d98core.fat import format_floppy

g = (77, 2, 8, 1024)
images.write_new_file(sys.argv[1], images.build_floppy("d88", g, format_floppy(g, "SMOKE"), "SMOKE"))
