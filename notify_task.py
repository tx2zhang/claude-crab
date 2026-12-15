r"""Pop the crow's 'Task made' bubble.

  python notify_task.py --title "Box design update" --desc "Back flap lists..." \
      [--image C:\path\a.png --image C:\path\b.png] [--url https://app.notion.com/p/...]
"""
import argparse

import tasks

ap = argparse.ArgumentParser()
ap.add_argument("--title", required=True)
ap.add_argument("--desc", default="")
ap.add_argument("--image", action="append", default=[])
ap.add_argument("--url")
a = ap.parse_args()
tasks.notify_task_made(a.title, a.desc, a.image, a.url)
print("queued")
