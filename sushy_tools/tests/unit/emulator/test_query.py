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

import base64
import tempfile

import flask
from oslotest import base

from sushy_tools.emulator import main
from sushy_tools.emulator import query
from sushy_tools import error
from sushy_tools.tests.unit.emulator import test_main


RESOURCES = {
    '/redfish/v1/Parent': {
        '@odata.id': '/redfish/v1/Parent',
        'Child': {'@odata.id': '/redfish/v1/Parent/Child'},
        'Members': [{'@odata.id': '/redfish/v1/Parent/Child'}],
        'Missing': {'@odata.id': '/redfish/v1/Parent/Missing'},
        'Invalid': {'@odata.id': '/redfish/v1/Parent/Invalid'},
        'External': {'@odata.id': 'http://example.com/redfish/v1/Child'},
        'Settings': {'@odata.id': '/redfish/v1/Parent/Child', 'Extra': 1},
        'Fragment': {'@odata.id': '/redfish/v1/Parent/Child#/Name'},
        'RelatedItem': [{'@odata.id': '/redfish/v1/Peer'}],
        'Links': {
            'Peer': {'@odata.id': '/redfish/v1/Peer'},
        },
    },
    '/redfish/v1/Parent/Child': {
        '@odata.id': '/redfish/v1/Parent/Child',
        'Name': 'Child',
        'Grandchild': {'@odata.id': '/redfish/v1/Parent/Child/Grandchild'},
    },
    '/redfish/v1/Parent/Child/Grandchild': {
        '@odata.id': '/redfish/v1/Parent/Child/Grandchild',
        'Name': 'Grandchild',
    },
    '/redfish/v1/Peer': {
        '@odata.id': '/redfish/v1/Peer',
        'Name': 'Peer',
        'Links': {'Parent': {'@odata.id': '/redfish/v1/Parent'}},
    },
}

LINK = {'@odata.id': '/redfish/v1/Parent/Child'}
PEER_LINK = {'@odata.id': '/redfish/v1/Peer'}
CHILD = dict(RESOURCES['/redfish/v1/Parent/Child'])
CHILD_EXPANDED = dict(
    CHILD, Grandchild=RESOURCES['/redfish/v1/Parent/Child/Grandchild'])
PEER = RESOURCES['/redfish/v1/Peer']


class ParseExpandTestCase(base.BaseTestCase):

    def test_parse(self):
        for value, expected in (('*', ('*', 1)), ('.', ('.', 1)),
                                ('~', ('~', 1)), ('.($levels=1)', ('.', 1)),
                                ('*($levels=3)', ('*', 3))):
            self.assertEqual(expected, query.parse_expand(value))

    def test_parse_invalid(self):
        for value in ('', 'all', '.($levels=)', '.($levels=a)',
                      '.($levels=0)', '.($levels=4)', '.(levels=1)',
                      '.($levels=1);'):
            self.assertRaises(error.BadRequest, query.parse_expand, value)


class BaseExpandTestCase(base.BaseTestCase):

    def setUp(self):
        super().setUp()
        app = flask.Flask(__name__)
        app.before_request(query.validate_request)
        app.after_request(query.process_response)
        app.register_error_handler(
            error.FishyError,
            lambda exc: (flask.jsonify(error=str(exc)), exc.code))

        self.fetched = []

        @app.route('/redfish/v1/<path:name>')
        def resource(name):
            path = f'/redfish/v1/{name}'
            self.fetched.append(path)
            if path == '/redfish/v1/Parent/Invalid':
                return flask.Response('{"Name": "Invalid",}',
                                      mimetype='application/json')
            try:
                return flask.jsonify(RESOURCES[path])
            except KeyError:
                return flask.jsonify(error='Not found', Related=LINK), 404

        self.flask_app = app
        self.app = app.test_client()

    def _get(self, expand):
        response = self.app.get('/redfish/v1/Parent',
                                query_string={'$expand': expand})
        self.assertEqual(200, response.status_code, response.data)
        return response.json


class ExpandTestCase(BaseExpandTestCase):

    def test_no_expand(self):
        response = self.app.get('/redfish/v1/Parent')
        self.assertEqual(RESOURCES['/redfish/v1/Parent'], response.json)

    def test_expand_no_links(self):
        result = self._get('.')

        self.assertEqual(CHILD, result['Child'])
        self.assertEqual([CHILD], result['Members'])
        self.assertEqual(PEER_LINK, result['Links']['Peer'])
        # Not a subordinate resource
        self.assertEqual([PEER_LINK], result['RelatedItem'])

    def test_expand_no_links_levels(self):
        result = self._get('.($levels=2)')

        self.assertEqual(CHILD_EXPANDED, result['Child'])
        self.assertEqual([CHILD_EXPANDED], result['Members'])
        self.assertEqual(PEER_LINK, result['Links']['Peer'])

    def test_expand_links(self):
        result = self._get('~')

        self.assertEqual(LINK, result['Child'])
        self.assertEqual([LINK], result['Members'])
        self.assertEqual([PEER_LINK], result['RelatedItem'])
        self.assertEqual(PEER, result['Links']['Peer'])

    def test_expand_links_levels(self):
        result = self._get('~($levels=2)')

        # The second level is not expanded further
        self.assertEqual(RESOURCES['/redfish/v1/Parent'],
                         result['Links']['Peer']['Links']['Parent'])

    def test_expand_all(self):
        result = self._get('*')

        self.assertEqual(CHILD, result['Child'])
        self.assertEqual([CHILD], result['Members'])
        self.assertEqual([PEER], result['RelatedItem'])
        self.assertEqual(PEER, result['Links']['Peer'])

    def test_fetched_once(self):
        self._get('*($levels=3)')

        # Every resource is requested once, even if linked many times
        self.assertEqual(sorted(set(self.fetched)), sorted(self.fetched))

    def test_not_expanded(self):
        result = self._get('*')

        self.assertEqual({'@odata.id': '/redfish/v1/Parent/Missing'},
                         result['Missing'])
        self.assertEqual({'@odata.id': '/redfish/v1/Parent/Invalid'},
                         result['Invalid'])
        self.assertEqual({'@odata.id': '/redfish/v1/Parent/Child#/Name'},
                         result['Fragment'])
        self.assertEqual(
            {'@odata.id': 'http://example.com/redfish/v1/Child'},
            result['External'])
        self.assertEqual({'@odata.id': '/redfish/v1/Parent/Child',
                          'Extra': 1},
                         result['Settings'])

    def test_error_response_not_expanded(self):
        response = self.app.get('/redfish/v1/Parent/Missing',
                                query_string={'$expand': '*'})
        self.assertEqual(404, response.status_code)
        self.assertEqual({'error': 'Not found', 'Related': LINK},
                         response.json)

    def test_invalid_json_not_expanded(self):
        response = self.app.get('/redfish/v1/Parent/Invalid',
                                query_string={'$expand': '*'})
        self.assertEqual(200, response.status_code)
        self.assertEqual(b'{"Name": "Invalid",}', response.data)


class AuthenticatedExpandTestCase(BaseExpandTestCase):
    """The expanded resources require the credentials of the request."""

    def setUp(self):
        super().setUp()
        auth_file = tempfile.NamedTemporaryFile()
        auth_file.write(test_main.TEST_PASSWD)
        auth_file.flush()
        self.addCleanup(auth_file.close)
        # NOTE: like for the emulator, /redfish/v1/Parent stands for
        # the service root, which does not require authentication.
        middleware = main.RedfishAuthMiddleware(self.flask_app.wsgi_app,
                                                auth_file.name)
        middleware._EXCLUDE_PATHS = frozenset(['redfish/v1/Parent'])
        self.flask_app.wsgi_app = middleware
        self.app.environ_base['HTTP_AUTHORIZATION'] = (
            'Basic ' + base64.b64encode(b'admin:password').decode())

    def test_authenticated_expanded(self):
        result = self._get('*')

        self.assertEqual(CHILD, result['Child'])
        self.assertEqual(PEER, result['Links']['Peer'])

    def test_unauthenticated_not_expanded(self):
        del self.app.environ_base['HTTP_AUTHORIZATION']
        result = self._get('*')

        self.assertEqual(LINK, result['Child'])
        self.assertEqual(PEER_LINK, result['Links']['Peer'])


class EmulatorExpandTestCase(test_main.EmulatorTestCase):

    @test_main.patch_resource('systems')
    @test_main.patch_resource('storage')
    def test_storage_collection_expanded(self, storage_mock, systems_mock):
        systems_mock.return_value.uuid.return_value = 'sys0'
        storage_mock.return_value.get_storage_col.return_value = [
            {
                "Id": "1",
                "Name": "Local Storage Controller",
                "StorageControllers": [
                    {
                        "MemberId": "0",
                        "Name": "Contoso Integrated RAID",
                        "SpeedGbps": 12
                    }
                ]
            }
        ]

        response = self.app.get('/redfish/v1/Systems/sys0/Storage',
                                query_string={'$expand': '.($levels=1)'})

        self.assertEqual(200, response.status_code, response.json)
        member, = response.json['Members']
        self.assertEqual('/redfish/v1/Systems/sys0/Storage/1',
                         member['@odata.id'])
        self.assertEqual('Local Storage Controller', member['Name'])
        self.assertEqual('Contoso Integrated RAID',
                         member['StorageControllers'][0]['Name'])

    def test_invalid_expand(self):
        response = self.app.get('/redfish/v1/',
                                query_string={'$expand': 'everything'})

        self.assertEqual(400, response.status_code)
        self.assertIn('$expand', response.json['error']['message'])

    def test_expand_ignored_for_post(self):
        response = self.app.post(
            '/redfish/v1/UpdateService/Actions/UpdateService.SimpleUpdate',
            query_string={'$expand': 'everything'}, json={})

        # NOTE: rejected by the action, not because of $expand
        self.assertEqual(400, response.status_code)
        self.assertNotIn('$expand', response.json['error']['message'])
