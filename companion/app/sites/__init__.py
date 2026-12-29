from .twitch import Twitch
from .youtube import YouTube

SITES = {site.name: site for site in (Twitch(), YouTube())}
