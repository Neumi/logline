from typing import Annotated

from fastapi import Depends, Request

from logline.core.runtime import Runtime


def get_runtime(request: Request) -> Runtime:
    runtime: Runtime = request.app.state.runtime
    return runtime


def get_author(request: Request) -> str:
    """Who made a change, as recorded in the settings history: Logline has one local
    user (``[user] name`` in the config). The one place to change for real logins."""
    runtime: Runtime = request.app.state.runtime
    return runtime.author


RuntimeDep = Annotated[Runtime, Depends(get_runtime)]
AuthorDep = Annotated[str, Depends(get_author)]
