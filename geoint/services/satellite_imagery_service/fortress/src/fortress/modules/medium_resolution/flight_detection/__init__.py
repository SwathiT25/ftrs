"""Fortress add-on `flight_detection`: aircraft counted in the pictures of watched places.

The engine (geoint `flight_detection`, run by the GPU inference service) finds aircraft in one picture. This package decides WHICH places are counted (an admin switch per
place), stores every count and every detected aircraft, compares each count with the previous clear observation, raises the in-app alert and the e-mail, lets people
review each box (confirm / reject), and exposes it all under /fortress/flight. The daily scan calls `application.service.count_for_scan_item` after the picture of a place is
ready; nothing here can stop a scan: a failure is recorded on the run, never raised into it.

Layers: domain/ (rules, settings) - infrastructure/ (store) - application/ (service) - api/ (routes, access policy). The tables live in the shared operations store (ops_schema).
"""
