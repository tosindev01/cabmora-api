from app.core.exceptions import EntityAlreadyExistsError
from app.core.security import hash_password
from app.domain.entities.user import User, UserRole, UserStatus
from app.domain.repositories.user_repository import UserRepository


class RegisterUser:
    def __init__(self, users: UserRepository) -> None:
        self._users = users

    async def execute(
        self,
        email: str,
        first_name: str,
        last_name: str,
        password: str,
        account_type: str = "customer",
    ) -> User:
        """Register a self-service customer or creator account with immediate activation.

        Creators are governed by the Cabmora Flow subscription model (starting
        with the 30-day free trial or chosen plan tier) rather than waiting on
        manual admin approval. The caller chooses `customer` or `creator` —
        never `admin`.
        """
        role = UserRole.CREATOR if account_type == "creator" else UserRole.CUSTOMER
        status = UserStatus.ACTIVE

        existing = await self._users.get_by_email(email.lower())
        if existing is not None:
            raise EntityAlreadyExistsError("An account with this email already exists")

        user = User(
            email=email.lower(),
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            hashed_password=hash_password(password),
            role=role,
            status=status,
        )
        return await self._users.add(user)
