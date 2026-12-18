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

TOKEN = os.environ.get('ACCESS_TOKEN') or os.environ.get('GITHUB_TOKEN') or ''
HEADERS = {'authorization': f'token {TOKEN}'} if TOKEN else {}
USER_NAME = os.environ.get('USER_NAME') or 'weirdyousuf'
BIRTHDAY = datetime.datetime(2003, 3, 13)
QUERY_COUNT = {
    'user_getter': 0,
    'follower_getter': 0,
    'graph_repos_stars': 0,
    'recursive_loc': 0,
    'loc_query': 0,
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


def stars_counter(edges):
    total_stars = 0
    for edge in edges:
        node = edge.get('node') or {}
        total_stars += int((node.get('stargazers') or {}).get('totalCount') or 0)
    return total_stars


def graph_repos_stars(count_type, owner_affiliation, cursor=None, stars_acc=0):
    query_count('graph_repos_stars')
    query = '''
    query ($owner_affiliation: [RepositoryAffiliation], $login: String!, $cursor: String) {
        user(login: $login) {
            repositories(first: 100, after: $cursor, ownerAffiliations: $owner_affiliation) {
                totalCount
                edges {
                    node {
                        ... on Repository {
                            nameWithOwner
                            stargazers {
                                totalCount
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
    request = simple_request(graph_repos_stars.__name__, query, variables)
    repos = request.json()['data']['user']['repositories']
    if count_type == 'repos':
        return int(repos['totalCount'])
    stars_acc += stars_counter(repos['edges'])
    if repos['pageInfo']['hasNextPage']:
        return graph_repos_stars(count_type, owner_affiliation, repos['pageInfo']['endCursor'], stars_acc)
    return stars_acc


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
    return cache_builder(edges, comment_size)


def cache_builder(edges, comment_size):
    """Merge cached repository commit/LOC totals by repo hash without dropping inaccessible private repo caches."""
    os.makedirs('cache', exist_ok=True)
    filename = f"cache/{hashlib.sha256(USER_NAME.encode('utf-8')).hexdigest()}.txt"
    comment_lines = [
        f"# Cached GitHub commit and LOC counters for {USER_NAME}\n",
        "# Format: <sha256(owner/repo)> <total_commits> <my_commits> <additions> <deletions>\n",
        "# Automatically maintained by today.py\n",
    ]
    while len(comment_lines) < comment_size:
        comment_lines.append("#\n")

    existing = {}
    ordered_hashes = []
    if os.path.exists(filename):
        with open(filename, 'r', encoding='utf-8') as f:
            raw_lines = f.readlines()
        for line in raw_lines:
            parts = line.strip().split()
            if len(parts) == 5 and len(parts[0]) == 64 and not line.startswith('#'):
                existing[parts[0]] = [int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])]
                ordered_hashes.append(parts[0])

    cached = True
    for edge in edges:
        node = edge.get('node') or {}
        name_with_owner = node.get('nameWithOwner') or ''
        if not name_with_owner:
            continue
        rhash = hashlib.sha256(name_with_owner.encode('utf-8')).hexdigest()
        ref = node.get('defaultBranchRef')
        total_history = int(((ref or {}).get('target') or {}).get('history', {}).get('totalCount') or 0) if ref else 0
        prev = existing.get(rhash)
        if prev is None or prev[0] != total_history:
            cached = False
            if total_history == 0:
                existing[rhash] = [0, 0, 0, 0]
            else:
                owner, repo_name = name_with_owner.split('/', 1)
                add_c, del_c, my_c = recursive_loc(owner, repo_name)
                existing[rhash] = [total_history, my_c, add_c, del_c]
            if rhash not in ordered_hashes:
                ordered_hashes.append(rhash)

    with open(filename, 'w', encoding='utf-8') as f:
        f.writelines(comment_lines[:comment_size])
        for rhash in ordered_hashes:
            tot, myc, add_c, del_c = existing[rhash]
            f.write(f"{rhash} {tot} {myc} {add_c} {del_c}\n")

    loc_add = sum(v[2] for v in existing.values())
    loc_del = sum(v[3] for v in existing.values())
    return [loc_add, loc_del, loc_add - loc_del, cached]


def commit_counter():
    filename = f"cache/{hashlib.sha256(USER_NAME.encode('utf-8')).hexdigest()}.txt"
    total_commits = 0
    if not os.path.exists(filename):
        return 0
    with open(filename, 'r', encoding='utf-8') as f:
        for line in f:
            parts = line.strip().split()
            if len(parts) == 5 and len(parts[0]) == 64 and not line.startswith('#'):
                total_commits += int(parts[2])
    return total_commits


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
    total_loc, _ = perf_counter(loc_query, ['OWNER', 'COLLABORATOR', 'ORGANIZATION_MEMBER'], 7)
    commit_data = commit_counter()
    star_data, _ = perf_counter(graph_repos_stars, 'stars', ['OWNER'])
    repo_data, _ = perf_counter(graph_repos_stars, 'repos', ['OWNER'])
    contrib_data, _ = perf_counter(graph_repos_stars, 'repos', ['OWNER', 'COLLABORATOR', 'ORGANIZATION_MEMBER'])
    follower_data, _ = perf_counter(follower_getter, USER_NAME)

    loc_formatted = [f"{x:,}" for x in total_loc[:3]]
    svg_overwrite('dark_mode.svg', age_data, commit_data, star_data, repo_data, contrib_data, follower_data, loc_formatted)
    svg_overwrite('light_mode.svg', age_data, commit_data, star_data, repo_data, contrib_data, follower_data, loc_formatted)

    print(
        f"Updated SVGs for {USER_NAME}: repos={repo_data}, contrib={contrib_data}, "
        f"stars={star_data}, commits={commit_data}, followers={follower_data}, loc={loc_formatted[2]}"
    )
