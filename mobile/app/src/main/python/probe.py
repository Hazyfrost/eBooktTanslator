import sys

def info():
    import pydantic, fastapi, lxml, uvicorn, httpx
    return "%s pydantic=%s fastapi=%s lxml=%s" % (sys.version, pydantic.VERSION, fastapi.__version__, lxml.__version__)
