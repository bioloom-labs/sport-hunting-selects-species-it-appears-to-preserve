# Sport hunting is not associated with declining conservation status of mammals

Data and code necessary to reproduce the analysis in the paper "Sport hunting is associated with improved conservation status of mammals" by JE Hill, KF Kellner, and JL Belant.

## Table of contents

* `Analysis_IUCN_human_use.Rmd`: The analysis code and explanation as an Rmarkdown document.
* `Dockerfile`: Configuration for the Docker container in which the analysis is run.
* `Makefile`: Specification for running the analysis with `make`.
* `README.md`: This file.
* `SportHuntingDataset_Oct6.csv`: Raw conservation and species use data from IUCN as CSV.
* `trees.nex`: Mammal taxonomic trees from VertLife used in the analysis, in NEXUS format. 

## Reproduce the paper results

1. Install dependencies. To run the analysis in a Docker container (preferred to exactly reproduce the results), only [Docker](https://www.docker.com/) and `make` must be manually installed. To run the analysis without Docker, install `make`, R (>=4.0), and the R packages `ape`, `phylolm`, `ROCR`, `knitr`, and `markdown`.
2. Run the analysis with Docker by calling `make docker` in the command line. You may have to use `sudo` and you may have to run this twice to get output files to copy out of the container. Run the analysis without Docker by calling `make`, or manually in R with the code `rmarkdown::render('Analysis_IUCN_human_use.Rmd')`.
3. The output should be an HTML file containing the results and one figure file.
