import urllib3


# A connection that is refused or times out fails on the first try, while a server that accepts the
# connection but then stops answering gets a second try. Redirects are still followed because GitHub
# serves release assets from another host.
RETRIES = urllib3.Retry(connect=0, read=1, other=0)
