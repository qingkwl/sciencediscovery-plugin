"""Public MCP overlap and per-message review cards."""
from copy import deepcopy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from package.plugins.research import setup_sd as sd, sources_server, extension as ui


class Sources(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tools = {t.name: t.model_dump() for t in await sources_server.SERVER.list_tools()}

    async def test_pinned_schemas(self):
        self.assertEqual(sd.source_contracts(), {name: sd.source_fingerprint(t)
                                                for name, t in self.tools.items()})

    async def test_match_contract_not_just_name(self):
        same = dict(self.tools['europe_pmc_search'], name='europe-pmc_search')
        wrong = dict(self.tools['arxiv_search'], inputSchema={})
        self.assertNotEqual(sd.source_fingerprint(wrong), sd.source_contracts()['arxiv_search'])
        async def rpc(method, args):
            if method == 'mcp.list':
                return dict(items=[dict(name='papers', connection_state='connected'),
                                   dict(name='closed', connection_state='disconnected'),
                                   dict(name='sdsources')])
            if method == 'mcp.show' and args['name']=='sdsources':
                return dict(item=dict(args=['-I', 'sources_server.py', '--host=pubmed_search']))
            if method == 'mcp.show' and args['name']=='papers':
                return dict(item=dict(connection_state='connected', tools=[same, wrong]))
            if method == 'mcp_app.list_tools' and args['server']=='papers':
                return dict(tools=[same,wrong])
            self.fail(method)
        plan = await sd.host_sources(rpc)
        self.assertEqual(plan, dict(used={'europe_pmc_search': dict(server='papers',
                        tool='europe-pmc_search')}, unavailable=['pubmed_search']))

    async def test_only_migrate_our_managed_flags(self):
        path = Path('/tmp/science.discovery.native/0.9.261/plugins/research')
        file = path / 'sources_server.py'
        with patch.object(sd, 'SCRIPT', path/'literature/server.py'):
            for extra, valid in ((['--host=arxiv_search'],True),(['--host=unknown'],False),
                                 (['--host=arxiv_search','unrelated'],False),(['anything'],False)):
                item = dict(command=sys.executable,transport='stdio',args=['-I',str(file)]+extra)
                self.assertEqual(sd.owned_prior(item,file,update_filter=True),valid)
                self.assertFalse(sd.owned_prior(item,file))
                self.assertFalse(sd.owned_prior(dict(item,env={'X':'1'}),file,update_filter=True))

    def test_no_permission_transfer(self):
        from types import SimpleNamespace
        state = {'mcp':'mcp_sdsources_arxiv_search'}
        target = 'mcp_publicpapers_arxiv_search'
        self.assertFalse(ui.permitted(SimpleNamespace(tool_name=target),state))
        call = SimpleNamespace(tool_name='tool_call',tool_call_id='t',arguments=dict(name=target,args={}))
        self.assertFalse(ui.permitted(call,state))
        self.assertTrue(ui.permitted(call,dict(mcp=target)))


class ReviewCards(unittest.TestCase):
    def test_result_belongs_to_single_request_and_confirmation(self):
        review = dict(id=2, request='first',results=[dict(role='role',content='private-review')])
        state = dict(active=0,mode='report',seq=2,chat_request='first',
                     branches=[dict(name='topic',notes=[],review=review)])
        self.assertIn('private-review',str(ui.chat_card(state)))
        state['chat_request'] = 'next'
        self.assertNotIn('private-review',str(ui.chat_card(state)))
        state['pending']=dict(kind='review',id='next-confirmation',model='text')
        original=deepcopy(state)
        self.assertFalse(ui.cancel_review(state,'cancel_review_old'))
        self.assertEqual(state,original)
        self.assertTrue(ui.cancel_review(state,'cancel_review_next-confirmation'))
        self.assertNotIn('private-review',str(ui.chat_card(state)))
        self.assertIn('已取消本次复核',str(ui.chat_card(state)))
        self.assertEqual(state['branches'],original['branches'])
        self.assertNotIn('pending',state)


class PaperRoute(unittest.IsolatedAsyncioTestCase):
    async def test_host_authorized_paper(self):
        from contextlib import asynccontextmanager
        provider = dict(server='papers', tool='arxiv_get_paper')
        name = 'mcp_papers_arxiv_get_paper'
        used = {'arxiv_get_paper':provider,
                'pdb_lookup_structure':dict(server='papers', tool='pdb_lookup_structure')}
        plan = dict(used=used)
        status = dict(hostSources=plan)
        self.assertEqual(list(sd.paper_providers(status)), [name])
        calls = []

        async def rpc(method, args):
            calls.append((method, args))
            return dict(structuredContent=dict(records=[]))

        @asynccontextmanager
        async def gateway():
            yield rpc

        with patch.object(sd, 'report', return_value=status), patch.object(
            sd, 'local_gateway', gateway
        ), patch.object(sd, 'host_sources', return_value=plan) as current:
            for permission,query in [(None,'1706.03762'), ('mcp_other_arxiv_get_paper','1706.03762'),
                                     (name,'arbitrary text')]:
                with self.assertRaises(sd.LiteratureUnavailable):
                    await sd.host_papers(permission,query,1)
            self.assertFalse(calls)
            result = await sd.host_papers(name,'1706.03762',1)
            self.assertEqual(result['provider'], name)
            self.assertEqual(result['source'],'arxivid')
            current.return_value = dict(used={})
            with self.assertRaises(sd.LiteratureUnavailable):
                await sd.host_papers(name,'1706.03762',1)
        self.assertEqual(calls, [('mcp_app.call_tool',dict(**provider,arguments=dict(identifier='1706.03762')))])

    async def test_no_fallback_to_aggregate_after_revoke(self):
        from package.plugins.research import agent_tools
        with patch.object(sd, 'search') as aggregate:
            result = await agent_tools.literature(None, {}, dict(active=0), dict(source='host',query='1706.03762'))
            self.assertIn('error', result)
            aggregate.assert_not_called()
