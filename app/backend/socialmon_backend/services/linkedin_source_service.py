from socialmon_backend.services.linkedin_config_service import (
    load_sources,
    add_source,
    update_source,
    delete_source,
    toggle_source,
)


def get_sources():

    data = load_sources()

    return data["sources"]


def create_source(
    name: str,
    url: str,
):

    return add_source(
        name,
        url,
    )


def edit_source(
    id: int,
    name: str,
    url: str,
):

    return update_source(
        id,
        name,
        url,
    )


def remove_source(
    id: int,
):

    return delete_source(id)


def enable_disable_source(
    id: int,
):

    return toggle_source(id)