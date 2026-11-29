#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""Redfish query parameters (DSP0266 "Query parameters")."""

import json
import re

import flask
from werkzeug import test as wz_test

from sushy_tools import error


EXPAND_PARAM = '$expand'

# Expand all hyperlinks, including those in the Links property.
EXPAND_ALL = '*'
# Expand the hyperlinks not in the Links property (subordinate resources).
EXPAND_NO_LINKS = '.'
# Expand only the hyperlinks in the Links property.
EXPAND_LINKS = '~'

MAX_LEVELS = 3

_EXPAND_RE = re.compile(r'^([*.~])(?:\(\$levels=(\d+)\))?$')

_ROOT_PREFIX = '/redfish/v1/'


def protocol_features():
    """The ServiceRoot ProtocolFeaturesSupported property."""
    return {
        'ExpandQuery': {
            'ExpandAll': True,
            'NoLinks': True,
            'Links': True,
            'Levels': True,
            'MaxLevels': MAX_LEVELS,
        },
        'ExcerptQuery': False,
        'FilterQuery': False,
        'OnlyMemberQuery': False,
        'SelectQuery': False,
    }


def parse_expand(value):
    """Parse the value of the $expand query parameter.

    :param value: the parameter value, e.g. ``.($levels=1)``.
    :returns: a tuple of the expand type and the number of levels.
    :raises: `BadRequest` if the value is invalid or out of range.
    """
    match = _EXPAND_RE.match(value)
    if not match:
        raise error.BadRequest(
            f'The value {value} of the query parameter {EXPAND_PARAM} is '
            f'not in the correct format, expected one of '
            f'{EXPAND_ALL}, {EXPAND_NO_LINKS} or {EXPAND_LINKS}, optionally '
            f'followed by ($levels=<number>)')

    levels = int(match.group(2)) if match.group(2) is not None else 1
    if not 1 <= levels <= MAX_LEVELS:
        raise error.BadRequest(
            f'The value {levels} of $levels in the query parameter '
            f'{EXPAND_PARAM} is out of range, it must be between 1 and '
            f'{MAX_LEVELS}')

    return match.group(1), levels


def _is_link(value):
    # NOTE: a hyperlink with a fragment (e.g. Thermal#/Redundancy/0) points
    # into a resource, not to a resource, so it is left as it is.
    return (isinstance(value, dict) and list(value) == ['@odata.id']
            and isinstance(value['@odata.id'], str)
            and value['@odata.id'].startswith(_ROOT_PREFIX)
            and '#' not in value['@odata.id'])


def _fetch(app, path, cache):
    """Get a resource by dispatching a request within the application.

    The request goes through the whole WSGI stack, authentication included,
    with the credentials of the current request. Results are cached in
    ``cache`` for the duration of the current request.
    """
    if path in cache:
        return cache[path]

    request = flask.request
    headers = {}
    if 'Authorization' in request.headers:
        headers['Authorization'] = request.headers['Authorization']
    client = wz_test.Client(app.wsgi_app)
    try:
        response = client.get(path, base_url=request.host_url,
                              headers=headers)
    except Exception as exc:
        app.logger.debug('Not expanding %s: %s', path, exc)
        response = None

    resource = None
    if response is None:
        pass
    elif response.status_code != 200 or not response.is_json:
        app.logger.debug('Not expanding %s: status code %s', path,
                         response.status_code)
    else:
        resource = response.get_json(silent=True)
        if not isinstance(resource, dict):
            app.logger.debug('Not expanding %s: invalid JSON', path)
            resource = None

    cache[path] = resource
    return resource


def expand(app, document, expand_type, levels, cache=None):
    """Expand the hyperlinks of a resource.

    Each hyperlink (an object with only ``@odata.id``) of the requested type
    is replaced by the resource it points to, which is expanded further
    until the requested number of levels is reached. Hyperlinks to resources
    that cannot be read are left as they are.

    With `EXPAND_NO_LINKS`, only hyperlinks to subordinate resources, i.e.
    whose path is below the path of the resource, are expanded.

    :param app: the Flask application.
    :param document: the resource, as decoded JSON.
    :param expand_type: `EXPAND_ALL`, `EXPAND_NO_LINKS` or `EXPAND_LINKS`.
    :param levels: the number of levels to expand.
    :param cache: a dict of the resources already fetched, by path.
    :returns: the expanded resource.
    """
    if cache is None:
        cache = {}

    base = document.get('@odata.id')
    prefix = base.rstrip('/') + '/' if isinstance(base, str) else None

    def wanted(link, in_links):
        if expand_type == EXPAND_ALL:
            return True
        if expand_type == EXPAND_LINKS:
            return in_links
        return (not in_links
                and (prefix is None or link['@odata.id'].startswith(prefix)))

    def expand_link(link):
        resource = _fetch(app, link['@odata.id'], cache)
        if resource is None:
            return link
        if levels > 1:
            resource = expand(app, resource, expand_type, levels - 1, cache)
        return resource

    def walk(value, in_links):
        if _is_link(value):
            return expand_link(value) if wanted(value, in_links) else value
        if isinstance(value, dict):
            return {key: walk(item, in_links or key == 'Links')
                    for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item, in_links) for item in value]
        return value

    return walk(document, False)


def validate_request():
    """Validate the query parameters of the current request.

    Registered to run before each request.
    """
    value = flask.request.args.get(EXPAND_PARAM)
    if value is not None and flask.request.method == 'GET':
        parse_expand(value)


def process_response(response):
    """Apply the query parameters of the current request to its response.

    Registered to run after each request.
    """
    value = flask.request.args.get(EXPAND_PARAM)
    if (value is None or flask.request.method != 'GET'
            or response.status_code != 200 or not response.is_json):
        return response

    document = response.get_json(silent=True)
    if not isinstance(document, dict):
        return response

    app = flask.current_app
    expand_type, levels = parse_expand(value)
    app.logger.debug('Expanding %s with %s', flask.request.path, value)
    cache = {flask.request.path: document}
    response.set_data(json.dumps(
        expand(app, document, expand_type, levels, cache), indent=4))
    return response
