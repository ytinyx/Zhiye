import uvicorn
from fastapi import FastAPI, Header, Cookie
from pydantic import BaseModel
from starlette.responses import JSONResponse, FileResponse, HTMLResponse, PlainTextResponse, Response

app = FastAPI(title='FastResponse')
class Item(BaseModel):
    name: str
    price: float
    is_offer: bool = None

# # 路由处理函数返回一个 Pydantic 模型实例，FastAPI 将自动将其转换为 JSON 格式，并作为响应发送给客户端：
@app.post("/items/return")
def create_item(item: Item):
    return item # JSONResponse

#使用 RedirectResponse 实现重定向，将客户端重定向到 /items/ 路由。
from fastapi.responses import RedirectResponse

@app.get("/redirect")
def redirect():
    print("Redirecting...")
    return RedirectResponse(url="/items/")

@app.get("/items")
def read_items():
    print("Reading items...")
    return {"items": [1, 2, 3]}


#使用 HTTPException 抛出异常，返回自定义的状态码和详细信息。
#以下实例在 item_id 为 42 会返回 404 状态码：
# from fastapi import HTTPException
#
# app = FastAPI()
#
# @app.get("/items/{item_id}")
# def read_item(item_id: int):
#     if item_id == 42:
#         raise HTTPException(status_code=404, detail="Item not found")
#     return {"item_id": item_id}


@app.get("/download/pdf")
def download_pdf():
    excel_path = "./data/hak180产品安全手册.pdf"
    # 返回文件并指定下载文件名
    return FileResponse(
        path=excel_path,
        filename="月度报表.pdf",
        media_type="application/pdf"
    )


@app.get("/hello")
def hello(name: str = "游客"):
    html_content = f"""
    <html>
        <body>
            <h1>你好，{name}！</h1>
        </body>
    </html>
    """
    return HTMLResponse(content=html_content, status_code=200)


@app.get("/text")
def get_text():
    return PlainTextResponse(content="<h1>这是纯文本响应<h1>", status_code=200)


from fastapi.responses import StreamingResponse
import asyncio

async def generate_stream():
    # 模拟流式输出（逐字返回）
    words = ["你", "好", "，", "这", "是", "流", "式", "响", "应"]
    for word in words:
        await asyncio.sleep(0.5)
        yield word.encode("utf-8")  # 流式输出需返回字节流

@app.get("/stream")
async def stream_response():
    return StreamingResponse(generate_stream(), media_type="text/event-stream")

@app.get("/custom")
def custom_response():
    # 返回二进制数据，指定自定义 MIME 类型
    return Response(
        content=b"custom binary data",
        media_type="application/octet-stream",
        status_code=200
    )

if __name__ == '__main__':
    uvicorn.run(app, host="0.0.0.0", port=8000)
