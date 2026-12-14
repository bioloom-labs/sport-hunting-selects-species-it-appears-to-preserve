# Start with R version 4.3.2 (one version behind for fixed package versions)
FROM rocker/r-ver:4.3.2

# Install R packages
RUN Rscript -e "install.packages(c('ape', 'phylolm', 'ROCR', 'knitr', 'markdown'))"

# Create a working directory
WORKDIR /iucn-humanuse

COPY Makefile .
COPY SportHuntingDataset_Oct6.csv .
COPY trees.nex .
COPY Analysis_IUCN_human_use.Rmd .

RUN make Analysis_IUCN_human_use.html

# Default to bash terminal when running docker image
CMD ["bash"]
