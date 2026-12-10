"""Who the users behind a phone are, and what each of their sessions does.

A phone stands for a cell's worth of subscribers. Each user gets a persona, and
each persona makes some actions more likely than others: most users only
scroll, few post. Every session opens the feed (from the app server) and loads
at least one thumbnail (from the edge cache), so a broken path always shows;
posts, chats and reels happen only when the dice say so.

Everything is drawn from one seeded generator, so the same seed gives the same
users and the same sequence of sessions, whatever the agents do.
"""

import random
from dataclasses import dataclass, field

# weight: share of users; post, chat, reel: chance per session
PERSONAS: dict[str, dict[str, float]] = {
    'scroller': {'weight': 0.45, 'post': 0.0, 'chat': 0.05, 'reel': 0.2},
    'chatter': {'weight': 0.25, 'post': 0.05, 'chat': 0.6, 'reel': 0.1},
    'poster': {'weight': 0.2, 'post': 0.4, 'chat': 0.2, 'reel': 0.2},
    'creator': {'weight': 0.1, 'post': 0.6, 'chat': 0.1, 'reel': 0.5},
}
THUMBS = 50  # thumbnails the edge cache serves
REELS = 10  # short videos the edge cache serves


@dataclass(frozen=True)
class User:
    id: str
    persona: str


@dataclass
class Session:
    user: str
    persona: str
    thumbs: list[int]
    post: str | None = None  # id of the photo post to publish, if any
    chat_to: str | None = None
    reel: int | None = None
    gap_s: float = 3.0  # wait before the next session starts
    actions: list[str] = field(default_factory=list)

    def plan(self) -> dict[str, object]:
        """What the phone's client gets to play."""
        return {'user': self.user, 'thumbs': self.thumbs, 'post': self.post, 'chat_to': self.chat_to, 'reel': self.reel}


def make_users(count: int, rng: random.Random, prefix: str = 'u') -> list[User]:
    names = list(PERSONAS)
    weights = [PERSONAS[n]['weight'] for n in names]
    return [User(f'{prefix}{i + 1}', rng.choices(names, weights)[0]) for i in range(count)]


class Planner:
    """An endless, reproducible stream of sessions from a phone's users."""

    def __init__(self, users: list[User], seed: int, *, mean_gap_s: float = 3.0, max_gap_s: float = 4.5, tag: str = ''):
        if not users:
            raise ValueError('a planner needs at least one user')
        self.users, self.rng = users, random.Random(seed)
        self.mean_gap, self.max_gap = mean_gap_s, max_gap_s
        self.tag = tag
        self.count = 0

    def next(self) -> Session:
        rng = self.rng
        self.count += 1
        user = rng.choice(self.users)
        odds = PERSONAS[user.persona]
        session = Session(
            user=user.id,
            persona=user.persona,
            thumbs=sorted(rng.sample(range(1, THUMBS + 1), rng.randint(1, 3))),
            gap_s=min(rng.expovariate(1 / self.mean_gap), self.max_gap),
        )
        session.actions = ['feed', 'thumbs']
        if rng.random() < odds['post']:
            session.post = f'{self.tag}{user.id}-p{self.count}'
            session.actions.append('post')
        if rng.random() < odds['chat']:
            session.chat_to = rng.choice([u.id for u in self.users if u.id != user.id] or [user.id])
            session.actions.append('chat')
        if rng.random() < odds['reel']:
            session.reel = rng.randint(1, REELS)
            session.actions.append('reel')
        return session
