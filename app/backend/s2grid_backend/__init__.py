"""S2 grid map backend (was S2_Grid-main).

Owns every path under ``/api/s2``. ``service.py`` is the ported query layer from
S2_Grid-main/app.py; ``main.py`` is the FastAPI shell that replaced its stdlib
http.server front end; ``config.py`` supplies the DSN and SMTP settings that used
to come from the sibling Gdelt project.
"""
