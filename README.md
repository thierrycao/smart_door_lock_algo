# Smart Door Lock Algorithm Tools

This repository contains the smart door lock workbench and the shared `face_detect` GUI/protocol module.

## Run

```bash
python -m pip install -r tools/face_detect/cup2_gui/requirements.txt
python -m tools.smart_door_lock_algo.launcher
```

Run tests with `python -m unittest discover -s tools/smart_door_lock_algo/tests -v`.
GitHub Actions builds Windows, Linux and macOS artifacts. Pushing a `v*` tag publishes a release.
