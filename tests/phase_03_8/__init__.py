"""Phase 03.8 tests.

This file makes ``tests/phase_03_8`` a package so its modules import as
``phase_03_8.test_*``.  Without it, ``test_data_agent_mcp_client.py`` here shares
the module name ``test_data_agent_mcp_client`` with ``tests/test_data_agent_mcp_client.py``;
under pytest's default import mode that breaks collection of the existing file and of
the four existing test modules that import helpers from it.
"""
