# 导入核心依赖：数据类、环境变量读取、路径处理
from dataclasses import dataclass
import os
from dotenv import load_dotenv

# 提前加载.env配置文件（必须在读取环境变量前执行，确保os.getenv能获取到值）
# 若.env不在项目根目录，可指定路径：load_dotenv(dotenv_path=Path(__file__).parent / ".env")
load_dotenv()


# 定义minerU服务配置
@dataclass
class LLMConfig:
    base_url: str
    api_key : str
    lv_model: str
    llm_model: str
    llm_temperature: float
    chat_models: str = ""

    @property
    def default_chat_model(self) -> str:
        return (self.llm_model or "").strip() or "qwen3-32b"

    @property
    def available_chat_models(self) -> list[str]:
        models = [value.strip() for value in self.chat_models.split(",")]
        models.append(self.default_chat_model)
        return list(dict.fromkeys(value for value in models if value))

lm_config = LLMConfig(
    base_url=os.getenv("OPENAI_BASE_URL"),
    api_key=os.getenv("OPENAI_API_KEY"),
    lv_model=os.getenv("VL_MODEL"),
    llm_model=os.getenv("LLM_DEFAULT_MODEL"),
    llm_temperature=float(os.getenv("LLM_DEFAULT_TEMPERATURE")),
    chat_models=os.getenv("LLM_CHAT_MODELS", ""),
)
