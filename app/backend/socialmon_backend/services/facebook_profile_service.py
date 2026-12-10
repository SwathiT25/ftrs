from socialmon_backend.services.facebook_config_service import (
    load_profiles,
    add_profile,
    update_profile,
    delete_profile,
    toggle_profile,
)


def get_profiles():

    return load_profiles()

def create_profile(
    name: str,
    url: str,
):

    return add_profile(
        name,
        url,
    )

def edit_profile(
    profile_id: int,
    name: str,
    url: str,
):

    return update_profile(
        profile_id,
        name,
        url,
    )

def remove_profile(
    profile_id: int,
):

    return delete_profile(
        profile_id
    )

def enable_disable_profile(
    profile_id: int,
):

    return toggle_profile(
        profile_id
    )
