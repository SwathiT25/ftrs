"""GeoInt Access Engine.

A complete login/authorization system whose *mechanics* are GeoInt's and whose *state, policy and
database* belong to a customer module. One engine instance exists per module (own cookie, own
store, own secrets, own permission namespace). GeoInt core never activates it: a deployment
without a customer module, or with ``access.mode = off``, never imports this package.

Import the submodules you need (``access.service``, ``access.bootstrap`` ...); this package
deliberately imports nothing at package level so merely importing it has no side effects.
"""
