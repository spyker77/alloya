from pathlib import Path


def targets_one_file(args: list[str]) -> bool:
    files = {Path(arg.split("::", 1)[0]) for arg in args}
    return len(files) == 1 and next(iter(files)).suffix == ".py"
