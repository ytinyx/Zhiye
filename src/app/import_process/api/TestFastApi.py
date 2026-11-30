import uvicorn
from fastapi import FastAPI, Header, Cookie

app = FastAPI()

@app.get("/") # 在/{参数}    路径参数     /?name=world  查询参数
# ..../delete?id=10  传统传参
# ..../delete/10  RestFul风格的API
# 分页查询：  /query/?page=1&size=10
#           /query/1/10
# POST 请求  参数在requestBody中  {}  流式
def read_root():
    # 业务逻辑
    return {"Hello": "World"} # JSONResponse

from fastapi import FastAPI

app = FastAPI()

# 访问 http://127.0.0.1:8000/
@app.get("/")
async def root():
    return {"message": "Hello World"}

# 访问 http://127.0.0.1:8000/items/5?q=somequery
# item_id: 路径参数 (自动转为 int)
# q: 查询参数 (可选，默认 None)
@app.get("/items/{item_id}")
async def read_item(item_id: int, q: str | None = None):
    return {"item_id": item_id, "q": q}

# 接收? skip=? & limit = ?
@app.get("/items1/")
def read_item(skip: int = 0, limit: int = 10):
    return {"skip": skip, "limit": limit}

# 展示如何定义数据结构，FastAPI 会自动进行类型检查和错误提示。
from pydantic import BaseModel

# 定义数据模型
class Item(BaseModel):
    name: str
    price: float
    is_offer: bool = None

# 使用 Header 和 Cookie 类型注解获取请求头和 Cookie 数据。
# POST 请求接收 JSON 数据
@app.post("/items/")
def create_item(item: Item):
    # item 已经是验证过的 Item 对象
    # 如果客户端传来的 price 是字符串 "abc"，FastAPI 会自动报错
    return {"item_name": item.name, "item_price": item.price}

# from fastapi import Header, Cookie
# from fastapi import FastAPI
#
# app = FastAPI()
#
@app.get("/items/")
def read_item(user_agent: str = Header(None), _ga: str = Cookie(None)):
    return {"User-Agent": user_agent, "Session-Token": _ga} # JSONResponse

if __name__ == '__main__':
    uvicorn.run(app, host="0.0.0.0", port=8000)
