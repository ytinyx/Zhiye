import os

from app.core.logger import logger

if __name__ == '__main__':
    import re

    # 1. re.compile() 预编译正则，适合重复使用，提升性能
    # 返回值：RegexPattern 对象（正则模板）
    pattern = re.compile(r'\d+')  # 匹配连续数字  * + ？

    # 2. match: 从【字符串开头】匹配
    # 返回值：匹配成功 → Match对象；匹配失败 → None
    match_res = pattern.match("123abc")
    match_res_none = pattern.match("45123abc")  # 开头不匹配，返回None
    print(match_res)
    print(match_res_none)

    # 3. search: 扫描整个字符串，找到【第一个】匹配项
    # 返回值：匹配成功→Match对象；失败→None
    match_res = pattern.search("aa456hello789world")
    print(match_res)
    if match_res:  # ✅ 必须判空！如果是None直接调用方法会抛异常
        full_text = match_res.group()  # group() / group(0)：获取【完整匹配字符串】，str类型
        start_idx = match_res.start()  # start()：整体匹配起始下标，int
        end_idx = match_res.end()  # end()：整体匹配结束下标，int
        span_tuple = match_res.span()  # span()，等价(start,end)，返回元组
        print(full_text, start_idx, end_idx, span_tuple)
    logger.info('-------------------------------')
    # 4. findall: 查找全部匹配内容
    # 返回值：list 列表，存放所有匹配到的字符串
    list_res = pattern.findall("111aa222bb333")
    print(list_res)
    # 5. finditer: 查找全部匹配，迭代器
    # 返回值：迭代器，迭代得到每一个 Match对象
    iter_res = pattern.finditer("111aa222bb333")
    print(iter_res)
    for match_res in iter_res:
        val = match_res.group()
        s = match_res.span()
        print(val, s)
    print('-------------------------------')

    # 6. sub 替换
    # 返回值：str，替换完成后的新字符串
    text = "a12bc3"
    rep = re.compile(r"\d+")
    str_res = rep.sub("X", text)  # # 简单替换，所有匹配内容替换为X
    print(str_res)
    # 7. split 按正则分割字符串
    # 返回值：list 分割后的字符串列表
    split_pat = re.compile(r"\s+")
    list_res2 = split_pat.split("hello         world            python")
    print(list_res2)
    # 8. re.escape() 转义正则特殊字符
    # 返回值：str，把字符串里面 . * + ? \ ()[] 等正则元字符全部加上转义\
    str_res_escape = re.escape("a.b*c+d?")
    print(str_res_escape)

    # ====================== 常用元字符速记 ======================
    # . 任意字符(除换行)  * 0次及以上 + 1次及以上 ? 0或1次
    # ^ 开头 $结尾 \d数字 \w字母数字下划线 \s空白字符
    # [] 字符集 | 或
    # 修饰符: re.I 忽略大小写  re.S .可以匹配换行
    #假设有字符串：`ab123ab456ab`，正则匹配`a.*b`（贪婪）和`a.*?b`（非贪婪）：

    # - 贪婪`a.*b`：匹配结果是`ab123ab456ab`（从第一个 a 到最后一个 b，尽可能多匹配）；
    #- 非贪婪`a.*?b`：匹配结果是`ab`（从第一个 a 到**第一个**b，尽可能少匹配）。
    str_content = "![]()123![]()456![]()"
    rep = re.compile(r"a.*?b")
    match_res = rep.findall(str_content)
    print(match_res)
