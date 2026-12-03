# VPC Definition
resource "aws_vpc" "main" {
  #checkov:skip=CKV2_AWS_11:VPC Flow Logs incur CloudWatch/S3 ingestion charges and are intentionally omitted for this low-cost single-node demo environment.
  cidr_block           = var.vpc_cidr
  enable_dns_hostnames = true
  enable_dns_support   = true

  tags = {
    Name = "orbitstack-vpc-${var.environment}"
  }
}

# Restrict all traffic on the VPC's default security group
resource "aws_default_security_group" "default" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "orbitstack-default-sg-restricted-${var.environment}"
  }
}

# Internet Gateway
resource "aws_internet_gateway" "gw" {
  vpc_id = aws_vpc.main.id

  tags = {
    Name = "orbitstack-igw-${var.environment}"
  }
}

# Public Subnets
resource "aws_subnet" "public" {
  #checkov:skip=CKV_AWS_130:Public subnets auto-assign public IPs so the single-node k3s cluster and ingress do not require NAT Gateways (~$32/mo savings).
  count                   = length(var.public_subnet_cidrs)
  vpc_id                  = aws_vpc.main.id
  cidr_block              = var.public_subnet_cidrs[count.index]
  availability_zone       = var.availability_zones[count.index]
  map_public_ip_on_launch = true

  tags = {
    Name                                   = "orbitstack-public-subnet-${count.index + 1}"
    "kubernetes.io/role/elb"               = "1"
    "kubernetes.io/cluster/orbitstack-k3s" = "shared"
  }
}

# Private Subnets
resource "aws_subnet" "private" {
  count             = length(var.private_subnet_cidrs)
  vpc_id            = aws_vpc.main.id
  cidr_block        = var.private_subnet_cidrs[count.index]
  availability_zone = var.availability_zones[count.index]

  tags = {
    Name                                   = "orbitstack-private-subnet-${count.index + 1}"
    "kubernetes.io/role/internal-elb"      = "1"
    "kubernetes.io/cluster/orbitstack-k3s" = "shared"
  }
}

# Public Route Table
resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.gw.id
  }

  tags = {
    Name = "orbitstack-public-route-table"
  }
}

# Route Table Associations for Public Subnets
resource "aws_route_table_association" "public" {
  count          = length(var.public_subnet_cidrs)
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}
