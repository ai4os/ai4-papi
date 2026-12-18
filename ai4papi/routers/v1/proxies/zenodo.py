"""
This route mimics Zenodo API and return results as is.

PAPI is acting as a proxy between the Dashboard and Zenodo because we want to
make *authenticated* calls with Zenodo. And we cannot have a Zenodo token in the
Dashboard because the calls are being run on the client side (ie. the client would see
the Zenodo token).
"""

import os
import re
import requests


from cachetools import cached, TTLCache
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPBearer

from ai4papi import auth


router = APIRouter(
    prefix="/zenodo",
    tags=["Proxies (Zenodo)"],
    responses={404: {"description": "Not found"}},
)
security = HTTPBearer()

# If available, authenticate the call to Zenodo to increase rate limit.
# https://developers.zenodo.org/#rate-limiting
API_URL = "https://zenodo.org"
session = requests.Session()
zenodo_token = os.environ.get("ZENODO_TOKEN", None)
if zenodo_token:
    session.headers = {
        "Authorization": f"Bearer {zenodo_token}",
    }


# Routes of the Zenodo API that can be proxied (full match)
ALLOWED_ROUTES = [
    r"communities(/[^/]+)*",
    r"records/[0-9]+(/[^/]+)*",
]


def is_allowed_route(api_route: str) -> bool:
    """
    Check that a Zenodo API route is allowed.

    Routes must fully match one of `ALLOWED_ROUTES`, and cannot contain empty, `.` or
    `..` segments (that would be normalized when sending the request, allowing to
    escape the allowlist) nor characters that could change how the URL is parsed.
    """
    if not isinstance(api_route, str) or re.search(r"[%\\?#\x00-\x1f\x7f]", api_route):
        return False
    if any(seg in ("", ".", "..") for seg in api_route.split("/")):
        return False
    return any(re.fullmatch(pattern, api_route) for pattern in ALLOWED_ROUTES)


@cached(cache=TTLCache(maxsize=1024, ttl=6 * 60 * 60))
def _zenodo_proxy(
    api_route: str,
    params: frozenset | None = None,
):
    """
    We use this hidden function to allow for caching responses.
    Otherwise error will be raised, because "authorization" param cannot be cached
    `TypeError: unhashable type: 'types.SimpleNamespace'`

    **Note**:
    - we use `frozenset` instead of `dict` because dicts are not hashable because they
      are mutable. To convert back and forth:
      ```
      fset = frozenset(d.items())  # to frozenset
      d = dict(fset)  # to dict
      ```
    """
    # To avoid security issues, only allow a subset of Zenodo API (to avoid users
    # using *our* Zenodo token to access or update other resources)
    if not is_allowed_route(api_route):
        raise HTTPException(
            status_code=400,
            detail=f"Zenodo API route not allowed. Allowed routes: {ALLOWED_ROUTES}",
        )

    # Make the call
    r = session.get(
        f"{API_URL}/api/{api_route}",
        params=params,
    )

    if not r.ok:
        raise HTTPException(
            status_code=500,
            detail="Failed to query Zenodo.",
        )

    return r.json()


@router.post("")
def zenodo_proxy(
    api_route: str,
    params: dict | None = None,
    authorization=Depends(security),
):
    """
    Zenodo proxy

    Parameters
    ----------
    * api_route:
      For example:
        - `communities/imagine-project/records`
        - `records/11195949/versions`
    * params:
      Any additional params the Zenodo call might need for that given route.
      For example, in when calling `communities/*/records`:
      ```
      {"q": "resource_type.type:dataset"}
      ```

    **Notes**:
    The method if a POST because GET methods with body are not supported in FastAPI [1,2].
    Zenodo API seems to support them, probably because it is using Elastic Search [3].
    [1]: https://github.com/tiangolo/fastapi/discussions/6450
    [2]: https://developer.mozilla.org/en-US/docs/Web/HTTP/Methods/GET
    [3]: https://github.com/whatwg/fetch/issues/551
    """
    # To avoid DDoS in Zenodo, only allow access to EGI authenticated users.
    _ = auth.get_user_info(token=authorization.credentials)

    # Convert params to frozenset
    if params is None:
        params = {}
    fparams = frozenset(params.items())

    return _zenodo_proxy(api_route, fparams)
