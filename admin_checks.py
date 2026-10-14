from __future__ import annotations

import asyncio

from discord import app_commands

import sheets


def require_admin(**discord_permissions: bool):
    """Allow active Vreeobot database admins or users with the original Discord permissions.

    This changes command authorization only; it does not grant Discord permissions
    or bypass permissions that the bot itself needs to perform an operation.
    """
    async def predicate(interaction) -> bool:
        if interaction.guild_id is None:
            return False

        if await asyncio.to_thread(sheets.is_admin_member, str(interaction.user.id)):
            return True

        permissions = getattr(interaction, "permissions", None)
        if permissions is None:
            permissions = getattr(interaction.user, "guild_permissions", None)
        if permissions is None:
            return False

        return all(
            getattr(permissions, name, False) == required
            for name, required in discord_permissions.items()
        )

    return app_commands.check(predicate)
