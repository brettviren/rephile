#!/usr/bin/env python3
'''
Main CLI to rephile
'''
import os
import shutil
import json
import click
import functools

from rephile import Rephile
from rephile.phashes import KINDS


cmddef = dict(context_settings=dict(help_option_names=['-h', '--help']))


@click.group(**cmddef)
@click.option("-c", "--cache",
              type=click.Path(dir_okay=False, file_okay=True,
                              resolve_path=True),
              envvar='REPHILE_CACHE',
              default=None,
              help="The rephile cache")
@click.option("-j", "--jobs", default=1,
              help="Number of concurrent jobs may be run")
@click.pass_context
def cli(ctx, cache, jobs):
    '''
    rephile refiles your files
    '''
    ctx.obj = Rephile(cache, jobs)


@cli.command("exif")
@click.argument("files", nargs=-1)
@click.pass_context
def exif(ctx, files):
    'Print EXIF as JSON'
    dat = ctx.obj.exif(files)
    click.echo(json.dumps(dat, indent=4))

@cli.command("phash")
@click.option("-k","--kind",default="perceptual",
              type=click.Choice(["all", "average", "perceptual",
                                 "difference", "wavelet",
                                 "color", "crop-resistant"]),
              help="The kind of phash")
@click.argument("files", nargs=-1)
@click.pass_context
def cmd_phash(ctx, kind, files):
    '''
    Calculate and display a pHash
    '''
    for fname, kind, phash in ctx.obj.phash(files, kind):
        print(fname, kind, str(phash))


kind_help = "Hash algorithm (or first three letters): " + ", ".join(KINDS)


@cli.command("phash-backfill")
@click.option("-k", "--kind", default="all", show_default=True, help=kind_help)
@click.option("-F", "--force", is_flag=True, help="Recompute existing hashes")
@click.pass_obj
def phash_backfill(rep, kind, force):
    'Compute missing perceptual hashes for cached files.'
    try:
        count = rep.backfill_phashes(kind, force)
    except ValueError as err:
        raise click.ClickException(str(err)) from err
    click.echo(f"{count} hashes written")


def similarity_options(func):
    func = click.option("-k", "--kind", default="perceptual",
                        show_default=True, help=kind_help)(func)
    return click.option("-t", "--threshold", type=click.FloatRange(min=0),
                        default=10, show_default=True,
                        help="Maximum distance, inclusive")(func)


def show_matches(search, target, kind, threshold):
    try:
        matches = search(target, kind, threshold)
    except (ValueError, OSError) as err:
        raise click.ClickException(str(err)) from err
    for dist, dig in matches:
        path = min((p.id for p in dig.paths), default="")
        click.echo(f"{dist} {dig.id} {path}".rstrip())


@cli.command("like-image")
@click.argument("image", type=click.Path(exists=True, dir_okay=False))
@similarity_options
@click.pass_obj
def like_image(rep, image, kind, threshold):
    'List cached images similar to IMAGE, closest first.'
    show_matches(rep.like_image, image, kind, threshold)


@cli.command("like-hash")
@click.argument("target_hash")
@similarity_options
@click.pass_obj
def like_hash(rep, target_hash, kind, threshold):
    'List cached images similar to TARGET_HASH, closest first.'
    show_matches(rep.like_hash, target_hash, kind, threshold)


@cli.command("hashsize")
@click.argument("files", nargs=-1)
@click.pass_context
def hashsize(ctx, files):
    'Print hash and size of files'
    hs = ctx.obj.hashsize(files)
    for p, (h, s) in zip(files, hs):
        click.echo(f"{s:10} {h} {p}")


@cli.command("init")
@click.pass_context
def init(ctx):
    'Initialize a rephile cache database'
    ctx.obj.init()


@cli.command("digest")
@click.option("-F", "--force", is_flag=True,
              help="Force an update to the cache")
@click.argument("files", nargs=-1)
@click.pass_context
def digest(ctx, force, files):
    'Import information about files'
    digs = ctx.obj.digest(files, force)
    for dig in digs:
        click.echo(dig.id)


def select_digests(func):
    '''
    CLI decorator used to give user ways to  select digests in various ways.
    '''
    @functools.wraps(func)
    def wrapper(*args, **kwds):
        return func(*args, **kwds)
    return wrapper


@cli.command("lines")
@click.option("-F", "--force", is_flag=True,
              help="Force an update to the cache")
@click.option("-f", "--format", default="{id}",
              help="F-string to apply to file metadata")
@click.option("-d", "--delimiter", default="\n",
              help="Delimiter of lines of text")
@click.argument("files", nargs=-1)
@click.pass_context
def lines(ctx, force, format, delimiter, files):
    'Format information about each file into one line of text.'
    from rephile.paths import asdict
    paths = ctx.obj.paths(files)

    lines = list()
    for p in paths:
        d = asdict(p)
        try:
            f = format.format(**d)
        except KeyError as err:
            print(f'{p}: {d}')
            raise
        lines.append(f)
    # [format.format(**asdict(p)) for p in paths]
    # delightfully dangerous
    # lines = [eval(f"f'{format}'", asdict(p)) for p in paths]

    text = delimiter.join(lines)
    print(text.encode("latin1").decode('unicode-escape'))


@cli.command("tag")
@click.option("-t", "--tag", multiple=True,
              help="A tag to add to the UserTags attribute of the files")
@click.argument("files", nargs=-1)
@click.pass_context
def tag(ctx, tag, files):
    '''
    Add or get user tags.

    If no tags are given with -t/--tag then tags will be retrieved.
    '''
    print("replace with call to rephile.tag functions")
    return

    # fixme: move this into tag.py and add interface to main.py
    from .dbtypes import Attribute, AttrType
    tag = list(tag)
    digs = ctx.obj.digest(files)
    fresh = list()
    for dig in digs:
        ut = dig.find_attr('UserTags')

        if tag:                 # setting

            if ut is None:      # new
                attr = Attribute(name='UserTags', text=' '.join(tag),
                                 atype=AttrType.string, digest_id=dig.id)
                fresh.append(attr)

            else:               # existing
                new = list(set(ut.text.split() + tag))
                new.sort()
                new = ' '.join(new)
                ut.text = new
                fresh.append(ut)
            continue
        # getting
        print(dig.paths[0].id, ut.text)
    if fresh:
        ctx.obj.session.add_all(fresh)
        ctx.obj.session.commit()
    return


@cli.command("render")
@click.option("-F", "--force", is_flag=True,
              help="Force an update to the cache")
@click.option("-t", "--template", type=click.Path(),
              help="A template file to render")
@click.argument("files", nargs=-1)
@click.pass_context
def render(ctx, force, template, files):
    '''Render template against model

    The model given to the template consists of:
    - paths :: array of Path objects corresponding to files list.
    - digs :: map from hash to Digest object spanning paths
    '''

    from rephile.templates import render as doit
    paths = ctx.obj.paths(files, force)
    digs = dict()
    for path in paths:
        dig = path.digest
        digs[dig.id] = dig

    model = dict(digs=digs, paths=paths)
    text = doit(template, model)
    print(text)


@cli.command("make")
@click.option("-n", "--dry-run", is_flag=True,
              help="Do or do not, there is no try.  Except using this flag")
@click.option("-F", "--force", is_flag=True,
              help="Force an update to the cache")
@click.option("-f", "--format", default="{SourceFile}",
              help="F-string to apply to file metadata")
@click.option("-m", "--method", default="copy",
              type=click.Choice(["copy", "move", "hard", "soft",]),
              help="Method for making a file from input files")
@click.argument("files", nargs=-1)
@click.pass_context
def make(ctx, dry_run, force, format, method, files):
    'Make new files from old'
    from rephile.paths import asdict

    paths = ctx.obj.paths(files)
    tgts = [format.format_map(**asdict(p)) for p in paths]

    for src, tgt in zip(files, tgts):
        if os.path.abspath(src) == os.path.abspath(tgt):
            print(f"same: {src} <--> {tgt}")
            return

        print(f"{method}: {src} ---> {tgt}")
        if dry_run:
            continue

        tgt_dir = os.path.dirname(tgt)
        if not os.path.exists(tgt_dir):
            os.makedirs(tgt_dir)

        if os.path.exists(tgt):
            os.remove(src)

        if method == "copy":
            shutil.copy(src, tgt, follow_symlinks=False)
            continue

        if method == "move":
            shutil.move(src, tgt)
            continue

        if method == "soft":
            if os.path.islink(src):
                os.symlink(os.path.realpath(src), tgt)
            else:
                os.symlink(src, tgt)
            continue

        if method == "hard":
            os.link(src, tgt)
            continue


@cli.command("asdata")
@click.argument("files", nargs=-1)
@click.pass_context
def asdata(ctx, files):
    'File info as avilable to format'
    from rephile.paths import asdict
    paths = ctx.obj.paths(files)
    text = json.dumps([asdict(p) for p in paths], indent=4)
    print(text)


@cli.command("imgur")
@click.option("-w", "--web", is_flag=True,
              help="Open resulting imgur links in web browser")
@click.argument("files", nargs=-1)
@click.pass_context
def imgur(ctx, web, files):
    '''Upload files to imgur.

    See docs for info about imgur api key.  We try to reuse setup for
    imgur-uploader.  https://pypi.org/project/imgur-uploader/
    '''
    from rephile.imgur import upload
    import webbrowser

    paths = ctx.obj.paths(files)
    for path in paths:
        url = upload(path.id)
        if not url:
            ctx.exit(-1)
        click.echo(url)
        if web:
            webbrowser.open(url)


@cli.command("0x0")
@click.option("-w", "--web", is_flag=True,
              help="Open resulting imgur links in web browser")
@click.argument("files", nargs=-1)
@click.pass_context
def ohecksoh(ctx, web, files):
    'Upload files to 0x0.st.'
    from rephile.ohecksoh import upload
    import webbrowser

    paths = ctx.obj.paths(files)
    for path in paths:
        url = upload(path.id)
        if not url:
            click.echo(f"failed to upload {path.id}")
            continue
        click.echo(url)
        if web:
            webbrowser.open(url)


def main():
    cli(obj=None)


if '__main__' == __name__:
    main()
