import calendar
import datetime
import hashlib
import os
import time
import requests
from lxml import etree

try:
    from dateutil import relativedelta as _relativedelta
except ImportError:
    _relativedelta = None

ACCESS_TOKEN = (os.environ.get('ACCESS_TOKEN') or '').strip()
GITHUB_TOKEN = (os.environ.get('GITHUB_TOKEN') or '').strip()
TOKEN = ACCESS_TOKEN or GITHUB_TOKEN
HEADERS = {'authorization': f'token {TOKEN}'} if TOKEN else {}
USER_NAME = (os.environ.get('USER_NAME') or 'weirdyousuf').strip()
BIRTHDAY = datetime.datetime(2003, 3, 13)
QUERY_COUNT = {
    'user_getter': 0,
    'follower_getter': 0,
    'graph_repos_stars': 0,
    'recursive_loc': 0,
    'loc_query': 0,
    'public_rest': 0,
}


def format_plural(unit):
    return 's' if unit != 1 else ''


def daily_readme(birthday):
    """Return elapsed lifetime as 'X years, Y months, Z days'."""
    today = datetime.datetime.today()
    if _relativedelta is not None:
        diff = _relativedelta.relativedelta(today, birthday)
        years, months, days = diff.years, diff.months, diff.days
    else:
        years = today.year - birthday.year
        months = today.month - birthday.month
        days = today.day - birthday.day
        if days < 0:
            prev_month = today.month - 1 or 12
            prev_year = today.year if today.month > 1 else today.year - 1
            days += calendar.monthrange(prev_year, prev_month)[1]
            months -= 1
        if months < 0:
            months += 12
            years -= 1
    suffix = ' \U0001f382' if (months == 0 and days == 0) else ''
    return f"{years} year{format_plural(years)}, {months} month{format_plural(months)}, {days} day{format_plural(days)}{suffix}"


def simple_request(func_name, query, variables):
    request = requests.post(
        'https://api.github.com/graphql',
        json={'query': query, 'variables': variables},
        headers=HEADERS,
        timeout=30,
    )
    if request.status_code == 200:
        payload = request.json()
        if 'errors' in payload and 'data' not in payload:
            raise Exception(func_name, 'GraphQL error', payload['errors'])
        return request
    raise Exception(func_name, 'failed with', request.status_code, request.text, QUERY_COUNT)


def fetch_public_repos_rest(username):
    """Fetch public repos and star counts without repo-scoped token filtering."""
    query_count('public_rest')
    repos = {}
    page = 1
    while page <= 10:
        res = requests.get(
            f'https://api.github.com/users/{username}/repos',
            params={'per_page': 100, 'page': page, 'type': 'owner'},
            headers={'Accept': 'application/vnd.github+json'},
            timeout=20,
        )
        if res.status_code != 200:
            break
        items = res.json()
        if not isinstance(items, list) or not items:
            break
        for r in items:
            full_name = r.get('full_name')
            if full_name:
                repos[full_name] = int(r.get('stargazers_count') or 0)
        if len(items) < 100:
            break
        page += 1
    return repos


def graph_contributed_repos():
    """Fetch external contributed repositories count via GraphQL."""
    query_count('graph_repos_stars')
    query = '''
    query ($login: String!) {
        user(login: $login) {
            repositoriesContributedTo(first: 1, includeUserRepositories: false) {
                totalCount
            }
        }
    }'''
    try:
        res = simple_request('graph_contributed_repos', query, {'login': USER_NAME})
        val = ((res.json().get('data') or {}).get('user') or {}).get('repositoriesContributedTo') or {}
        return int(val.get('totalCount') or 0)
    except Exception:
        return 0


def recursive_loc(owner, repo_name, addition_total=0, deletion_total=0, my_commits=0, cursor=None):
    query_count('recursive_loc')
    query = '''
    query ($repo_name: String!, $owner: String!, $cursor: String) {
        repository(name: $repo_name, owner: $owner) {
            defaultBranchRef {
                target {
                    ... on Commit {
                        history(first: 100, after: $cursor) {
                            totalCount
                            edges {
                                node {
                                    ... on Commit {
                                        committedDate
                                    }
                                    author {
                                        user {
                                            id
                                        }
                                    }
                                    deletions
                                    additions
                                }
                            }
                            pageInfo {
                                endCursor
                                hasNextPage
                            }
                        }
                    }
                }
            }
        }
    }'''
    variables = {'repo_name': repo_name, 'owner': owner, 'cursor': cursor}
    request = requests.post(
        'https://api.github.com/graphql',
        json={'query': query, 'variables': variables},
        headers=HEADERS,
        timeout=30,
    )
    if request.status_code != 200:
        if request.status_code == 403:
            raise Exception('GitHub API rate limit reached')
        raise Exception('recursive_loc() failed with', request.status_code, request.text)
    ref = ((request.json().get('data') or {}).get('repository') or {}).get('defaultBranchRef')
    if ref is None:
        return addition_total, deletion_total, my_commits
    history = (ref.get('target') or {}).get('history') or {'edges': [], 'pageInfo': {'hasNextPage': False}}
    for edge in history.get('edges') or []:
        node = edge.get('node') or {}
        author_user = (node.get('author') or {}).get('user')
        if author_user == OWNER_ID:
            my_commits += 1
            addition_total += int(node.get('additions') or 0)
            deletion_total += int(node.get('deletions') or 0)
    if not history.get('edges') or not (history.get('pageInfo') or {}).get('hasNextPage'):
        return addition_total, deletion_total, my_commits
    return recursive_loc(
        owner,
        repo_name,
        addition_total,
        deletion_total,
        my_commits,
        history['pageInfo']['endCursor'],
    )


def loc_query(owner_affiliation, comment_size=7, cursor=None, edges=None):
    if edges is None:
        edges = []
    query_count('loc_query')
    query = '''
    query ($owner_affiliation: [RepositoryAffiliation], $login: String!, $cursor: String) {
        user(login: $login) {
            repositories(first: 60, after: $cursor, ownerAffiliations: $owner_affiliation) {
                edges {
                    node {
                        ... on Repository {
                            nameWithOwner
                            isPrivate
                            stargazers {
                                totalCount
                            }
                            defaultBranchRef {
                                target {
                                    ... on Commit {
                                        history {
                                            totalCount
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
                pageInfo {
                    endCursor
                    hasNextPage
                }
            }
        }
    }'''
    variables = {'owner_affiliation': owner_affiliation, 'login': USER_NAME, 'cursor': cursor}
    request = simple_request(loc_query.__name__, query, variables)
    repos = request.json()['data']['user']['repositories']
    edges.extend(repos['edges'])
    if repos['pageInfo']['hasNextPage']:
        return loc_query(owner_affiliation, comment_size, repos['pageInfo']['endCursor'], edges)
    public_stars = fetch_public_repos_rest(USER_NAME)
    return cache_builder(edges, public_stars, comment_size)


def cache_builder(edges, public_stars, comment_size):
    """Merge per-repo commit, LOC, and star counts by SHA-256 hash without wiping private caches under GITHUB_TOKEN."""
    os.makedirs('cache', exist_ok=True)
    filename = f"cache/{hashlib.sha256(USER_NAME.encode('utf-8')).hexdigest()}.txt"
    comment_lines = [
        f"# Cached GitHub commit, LOC, and star counters for {USER_NAME}\n",
        "# Format: <sha256(owner/repo)> <total_commits> <my_commits> <additions> <deletions> <stars>\n",
        "# Automatically maintained by today.py\n",
    ]
    while len(comment_lines) < comment_size:
        comment_lines.append("#\n")

    existing = {}
    ordered_hashes = []
    if os.path.exists(filename):
        with open(filename, 'r', encoding='utf-8') as f:
            for line in f:
                parts = line.strip().split()
                if len(parts) >= 5 and len(parts[0]) == 64 and not line.startswith('#'):
                    stars_val = int(parts[5]) if len(parts) >= 6 else 0
                    existing[parts[0]] = [int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4]), stars_val]
                    ordered_hashes.append(parts[0])

    seen_graph = set()
    for edge in edges:
        node = edge.get('node') or {}
        name_with_owner = node.get('nameWithOwner') or ''
        if not name_with_owner:
            continue
        seen_graph.add(name_with_owner)
        rhash = hashlib.sha256(name_with_owner.encode('utf-8')).hexdigest()
        ref = node.get('defaultBranchRef')
        total_history = int(((ref or {}).get('target') or {}).get('history', {}).get('totalCount') or 0) if ref else 0
        g_stars = int(((node.get('stargazers') or {}).get('totalCount')) or 0)
        rest_stars = public_stars.get(name_with_owner)
        # Prefer unauthenticated REST star count for public repos when GITHUB_TOKEN censors stargazers
        star_val = rest_stars if (rest_stars is not None and (not ACCESS_TOKEN or rest_stars >= g_stars)) else g_stars

        prev = existing.get(rhash)
        if prev is None or prev[0] != total_history:
            if total_history == 0:
                existing[rhash] = [0, 0, 0, 0, star_val]
            else:
                owner, repo_name = name_with_owner.split('/', 1)
                add_c, del_c, my_c = recursive_loc(owner, repo_name)
                existing[rhash] = [total_history, my_c, add_c, del_c, star_val]
        else:
            if rest_stars is not None or ACCESS_TOKEN:
                existing[rhash][4] = star_val
        if rhash not in ordered_hashes:
            ordered_hashes.append(rhash)

    # Also ensure public repos seen via REST are tracked even if GraphQL omitted them
    for full_name, rest_stars in public_stars.items():
        rhash = hashlib.sha256(full_name.encode('utf-8')).hexdigest()
        if rhash not in existing:
            existing[rhash] = [0, 0, 0, 0, rest_stars]
            ordered_hashes.append(rhash)
        elif full_name not in seen_graph:
            existing[rhash][4] = rest_stars

    with open(filename, 'w', encoding='utf-8') as f:
        f.writelines(comment_lines[:comment_size])
        for rhash in ordered_hashes:
            tot, myc, add_c, del_c, st = existing[rhash]
            f.write(f"{rhash} {tot} {myc} {add_c} {del_c} {st}\n")

    loc_add = sum(v[2] for v in existing.values())
    loc_del = sum(v[3] for v in existing.values())
    total_commits = sum(v[1] for v in existing.values())
    total_stars = sum(v[4] for v in existing.values())
    total_repos = len(existing)
    return {
        'loc_add': loc_add,
        'loc_del': loc_del,
        'loc_net': loc_add - loc_del,
        'commits': total_commits,
        'stars': total_stars,
        'repos': total_repos,
    }


def justify_dots(total_width, fixed_chars, value_str):
    just_len = max(0, total_width - fixed_chars - len(value_str))
    if just_len == 0:
        return ''
    if just_len == 1:
        return ' '
    if just_len == 2:
        return '. '
    return ' ' + ('.' * (just_len - 2)) + ' '


def find_and_replace(root, element_id, new_text):
    el = root.find(f".//*[@id='{element_id}']")
    if el is not None:
        el.text = new_text


def svg_overwrite(filename, age_data, commit_data, star_data, repo_data, contrib_data, follower_data, loc_vals):
    tree = etree.parse(filename)
    root = tree.getroot()

    age_str = str(age_data)
    find_and_replace(root, 'age_data', age_str)
    find_and_replace(root, 'age_data_dots', justify_dots(60, len('. Uptime:'), age_str))

    repo_str = f"{repo_data:,}"
    contrib_str = f"{contrib_data:,}"
    find_and_replace(root, 'repo_data', repo_str)
    find_and_replace(root, 'contrib_data', contrib_str)
    find_and_replace(
        root,
        'repo_data_dots',
        justify_dots(35, len('. Repos:') + len(' {Contributed: }') + len(contrib_str), repo_str),
    )

    star_str = f"{star_data:,}"
    find_and_replace(root, 'star_data', star_str)
    find_and_replace(root, 'star_data_dots', justify_dots(22, len('Stars:'), star_str))

    commit_str = f"{commit_data:,}"
    find_and_replace(root, 'commit_data', commit_str)
    find_and_replace(root, 'commit_data_dots', justify_dots(35, len('. Commits:'), commit_str))

    follower_str = f"{follower_data:,}"
    find_and_replace(root, 'follower_data', follower_str)
    find_and_replace(root, 'follower_data_dots', justify_dots(22, len('Followers:'), follower_str))

    loc_add_str, loc_del_str, loc_net_str = loc_vals
    loc_suffix = f" ( {loc_add_str}++, {loc_del_str}-- )"
    find_and_replace(root, 'loc_data', loc_net_str)
    find_and_replace(root, 'loc_add', loc_add_str)
    find_and_replace(root, 'loc_del', loc_del_str)
    find_and_replace(
        root,
        'loc_data_dots',
        justify_dots(60, len('. Lines of Code on GitHub:') + len(loc_suffix), loc_net_str),
    )

    tree.write(filename, encoding='utf-8', xml_declaration=True)


def user_getter(username):
    query_count('user_getter')
    query = '''
    query($login: String!) {
        user(login: $login) {
            id
            createdAt
        }
    }'''
    request = simple_request(user_getter.__name__, query, {'login': username})
    user = request.json()['data']['user']
    return {'id': user['id']}, user['createdAt']


def follower_getter(username):
    query_count('follower_getter')
    try:
        res = requests.get(
            f'https://api.github.com/users/{username}',
            headers={'Accept': 'application/vnd.github+json'},
            timeout=20,
        )
        if res.status_code == 200:
            return int(res.json().get('followers') or 0)
    except Exception:
        pass
    query = '''
    query($login: String!) {
        user(login: $login) {
            followers {
                totalCount
            }
        }
    }'''
    request = simple_request(follower_getter.__name__, query, {'login': username})
    return int(request.json()['data']['user']['followers']['totalCount'])


def query_count(funct_id):
    QUERY_COUNT[funct_id] += 1


def perf_counter(funct, *args):
    start = time.perf_counter()
    res = funct(*args)
    return res, time.perf_counter() - start


if __name__ == '__main__':
    if not TOKEN:
        raise SystemExit('ACCESS_TOKEN or GITHUB_TOKEN must be set')
    user_data, _ = perf_counter(user_getter, USER_NAME)
    OWNER_ID, acc_date = user_data
    age_data, _ = perf_counter(daily_readme, BIRTHDAY)
    stats, _ = perf_counter(loc_query, ['OWNER', 'COLLABORATOR', 'ORGANIZATION_MEMBER'], 7)
    ext_contrib = graph_contributed_repos()

    repo_data = stats['repos']
    contrib_data = stats['repos'] + ext_contrib
    star_data = stats['stars']
    commit_data = stats['commits']
    follower_data, _ = perf_counter(follower_getter, USER_NAME)

    loc_formatted = [f"{stats['loc_add']:,}", f"{stats['loc_del']:,}", f"{stats['loc_net']:,}"]
    svg_overwrite('dark_mode.svg', age_data, commit_data, star_data, repo_data, contrib_data, follower_data, loc_formatted)
    svg_overwrite('light_mode.svg', age_data, commit_data, star_data, repo_data, contrib_data, follower_data, loc_formatted)

    print(
        f"Updated SVGs for {USER_NAME}: repos={repo_data}, contrib={contrib_data}, "
        f"stars={star_data}, commits={commit_data}, followers={follower_data}, loc={loc_formatted[2]}"
    )
