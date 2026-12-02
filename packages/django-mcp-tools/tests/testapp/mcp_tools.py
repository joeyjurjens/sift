from django.contrib.auth import get_user_model

from django_mcp_tools import add_instructions, current_request, current_user, tool

add_instructions("whoami says who you are.")


@tool(read_only=True)
def whoami() -> dict[str, str | None]:
    """Who the tool runs for."""
    request = current_request()
    return {
        "user": current_user().get_username() or None,
        "host": request.get_host() if request is not None else None,
    }


@tool(permissions=["auth.view_user"], read_only=True)
def count_users() -> int:
    """How many users there are: sync, using the ORM."""
    return get_user_model().objects.count()


@tool(permissions=["auth.view_user"], read_only=True)
async def count_users_async(active_only: bool = False) -> int:
    """The same, async."""
    users = get_user_model().objects.all()
    if active_only:
        users = users.filter(is_active=True)
    return await users.acount()


@tool(permissions=["auth.delete_user"], destructive=True)
def remove_user(username: str) -> str:
    """Delete a user."""
    get_user_model().objects.get(username=username).delete()
    return f"Removed {username}."
