from pathlib import Path

import rich_click as click

from ..utils.console import stdout
from ..utils.local_run import upload_kept_results


@click.command()
@click.argument("results", type=click.Path(path_type=Path, exists=True, dir_okay=False))
def upload(results: Path, **kwargs):
    """Upload the results of a local run that Satori did not take when it ended."""
    job_id = upload_kept_results(results)
    stdout.print(f"Results uploaded. To see them: satori job {job_id}")
