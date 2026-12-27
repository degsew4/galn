"""Unpacks the SIGNING_KEY secret (password:keystore-in-base64) for the release build.

    SIGNING_KEY=... python tools/read_signing_key.py KEYSTORE_FILE     prints the password

When the secret is wrong it says how, and never shows any of it: the build log is public.
"""
import base64
import binascii
import os
import sys


def stop(problem: str):
    print(f"::error::SIGNING_KEY is not right: {problem} Paste all of SIGNING_KEY.txt again.", file=sys.stderr)
    raise SystemExit(1)


START, END = "=====GALN-KEY-START=====", "=====GALN-KEY-END====="  # so that a partial copy is easy to see
value = "".join(os.environ.get("SIGNING_KEY", "").split()).strip("\ufeff\"'`")
if (START in value) != (END in value):
    stop(f"the {'end' if START in value else 'beginning'} was not copied.")
if START in value:
    value = value.split(START, 1)[1].split(END, 1)[0]
if value.startswith("sk-ant-"):
    stop("it holds an AI key (sk-ant-...). That one belongs in ANTHROPIC_API_KEY.")
password, colon, encoded = value.partition(":")
if not colon:
    stop(f"it has {len(value)} characters and no ':' near the start, so it is another text or only a part.")
try:
    keystore = base64.b64decode(encoded, validate=True)
except binascii.Error:
    stop(f"it has {len(value)} characters, and some are missing or do not belong.")
if len(keystore) < 1000 or keystore[0] != 0x30 or int.from_bytes(keystore[2:4], "big") + 4 != len(keystore):
    stop(f"it has {len(value)} characters, so a part is missing.")
with open(sys.argv[1], "wb") as f:
    f.write(keystore)
print(password)
