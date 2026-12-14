Analysis_IUCN_human_use.html: Analysis_IUCN_human_use.Rmd SportHuntingDataset_Oct6.csv trees.nex
	Rscript -e 'knitr::knit("Analysis_IUCN_human_use.Rmd")'
	Rscript -e 'markdown::mark_html("Analysis_IUCN_human_use.md", output="Analysis_IUCN_human_use.html")'
	rm -rf Analysis_IUCN_human_use.md Analysis_IUCN_human_use/ figure/

# For some reason you often have to run this twice to actually get the files
# to copy out of the container
docker:
	sudo docker image build -t iucn-humanuse .
	$(eval ID = $(shell docker create iucn-humanuse))
	sudo docker cp $(ID):/iucn-humanuse/Analysis_IUCN_human_use.html .
	sudo docker cp $(ID):/iucn-humanuse/Figure_1.tiff .
	sudo docker rm -v $(ID)
