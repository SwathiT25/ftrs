from socialmon_backend.services.instagram_config_service import (
    load_profiles,
    add_profile,
    update_profile,
    delete_profile,
    toggle_profile,
)


def get_profiles():

    data = load_profiles()

    return data["profiles"]

def create_profile(profile: str):

    return add_profile(profile)

def edit_profile(
    profile_id: int,
    profile: str,
):

    return update_profile(
        profile_id,
        profile,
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
