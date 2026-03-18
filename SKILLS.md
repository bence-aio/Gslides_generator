# Skills Registry

This project uses the following skills for the 2-agent Google Slides pipeline.

## Agent 1 (Planner)
- `extract_pdf_figures` (custom local skill/tool)  
  Link: local script `pipeline/extract_pdf_figures.py`
- `pdf`  
  Link: https://skills.sh/anthropics/skills/pdf
- `docx`  
  Link: https://skills.sh/anthropics/skills/docx
- `pptx`  
  Link: https://skills.sh/anthropics/skills/pptx
- `content-strategy`  
  Link: https://skills.sh/coreyhaines31/marketingskills/content-strategy
- `copywriting`  
  Link: https://skills.sh/coreyhaines31/marketingskills/copywriting
- `theme-factory`  
  Link: https://skills.sh/anthropics/skills/theme-factory
- `presentation-design`  
  Link: https://skills.sh/jwynia/agent-skills/presentation-design

## Agent 2 (Renderer)
- `gws-shared`  
  Link: https://skills.sh/googleworkspace/cli/gws-shared
- `gws-slides`  
  Link: https://skills.sh/googleworkspace/cli/gws-slides
- `gws-drive`  
  Link: https://skills.sh/googleworkspace/cli/gws-drive

## Installation Commands
```bash
npx skills add --yes --global https://github.com/anthropics/skills --skill pdf
npx skills add --yes --global https://github.com/anthropics/skills --skill docx
npx skills add --yes --global https://github.com/anthropics/skills --skill pptx
npx skills add --yes --global https://github.com/coreyhaines31/marketingskills --skill content-strategy
npx skills add --yes --global https://github.com/coreyhaines31/marketingskills --skill copywriting
npx skills add --yes --global https://github.com/anthropics/skills --skill theme-factory
npx skills add --yes --global https://github.com/googleworkspace/cli --skill gws-shared
npx skills add --yes --global https://github.com/googleworkspace/cli --skill gws-slides
npx skills add --yes --global https://github.com/googleworkspace/cli --skill gws-drive
```

## Notes
- Skills were installed globally into `~/.agents/skills/`.
- Review third-party skills before production use.
