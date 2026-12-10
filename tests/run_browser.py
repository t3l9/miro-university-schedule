"""Run each browser scenario on its own temporary server; never use live data."""
import argparse
from browser_design import main, check_browser
from browser_contract import check_contract
from browser_editor import check_editor
from browser_resources import check as check_resources
from browser_state_export import check as check_state
from browser_visual import check_visual

CHECKS={'design':check_browser,'contract':check_contract,'editor':check_editor,
        'resources':check_resources,'state':check_state,'visual':check_visual}


def run():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('scenarios',nargs='*',choices=tuple(CHECKS),default=list(CHECKS))
    arguments=parser.parse_args()
    for name in arguments.scenarios:
        print('Running browser scenario:',name,flush=True)
        main(CHECKS[name])


if __name__=='__main__':run()
