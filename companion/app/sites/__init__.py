from .twitch import Twitch

SITES = {site.name: site for site in (Twitch(),)}
