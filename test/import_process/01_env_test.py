import os
from dotenv import load_dotenv

load_dotenv(
    override=True
)

print(os.environ.get("BGE_M3_PATH"))
print(os.environ.get("LOG_FILE_RETENTION"))
# load_dotenv(override=True) → 输出 dotenv_val（.env覆盖系统）

