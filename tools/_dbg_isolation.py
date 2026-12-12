def f(settings):
    client_height = 920

    base_height = settings.get("client_height")

    if base_height <= 0:
        base_height = client_height
    top1 = base_height
    height = 730
    top = top1
    if top + height > 1040:
        top = 1040 - height
    return top


g = dict(f.__globals__)
bad = {"client_height": 0}
print("result", f(bad))
g["f"] = None
code = f.__code__
print("constants", code.co_consts)
print("names", code.co_names)
