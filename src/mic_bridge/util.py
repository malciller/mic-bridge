import subprocess
import time


def log(message):
    print(time.strftime("%H:%M:%S"), message, flush=True)


def run_cmd(args, input_text=None, timeout=5):
    return subprocess.run(
        args,
        input=input_text,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
