# Ubuntu 22.04 LTS AMI Lookup
data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

# EC2 Instance running lightweight k3s Kubernetes
resource "aws_instance" "k3s_node" {
  ami                  = data.aws_ami.ubuntu.id
  instance_type        = var.instance_type
  subnet_id            = aws_subnet.public[0].id
  vpc_security_group_ids = [aws_security_group.k3s_node.id]
  iam_instance_profile = aws_iam_instance_profile.k3s_node.name
  key_name             = var.ssh_key_name != "" ? var.ssh_key_name : null

  root_block_device {
    volume_size           = 30
    volume_type           = "gp3"
    encrypted             = true
    delete_on_termination = true
  }

  user_data = <<-EOF
              #!/bin/bash
              set -e

              # Update packages
              apt-get update -y
              apt-get install -y curl git apt-transport-https ca-certificates software-properties-common

              # Install lightweight single-node k3s cluster
              # Write kubeconfig with 644 permissions for remote retrieval
              curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="--write-kubeconfig-mode 644 --tls-san $(curl -s http://169.254.169.254/latest/meta-data/public-ipv4)" sh -

              # Wait for k3s node to reach Ready state
              echo "Waiting for k3s cluster readiness..."
              until /usr/local/bin/kubectl get nodes | grep -q ' Ready'; do
                sleep 2
              done

              # Install Sealed Secrets Controller
              echo "Installing Sealed Secrets controller..."
              /usr/local/bin/kubectl apply -f https://github.com/bitnami-labs/sealed-secrets/releases/download/v0.27.1/controller.yaml

              # Install Helm and bootstrap Argo CD for GitOps continuous delivery
              echo "Installing Helm..."
              curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
              export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

              echo "Bootstrapping Argo CD via Helm..."
              helm repo add argo https://argoproj.github.io/argo-helm
              helm repo update
              helm upgrade --install argocd argo/argo-cd \
                --namespace argocd \
                --create-namespace \
                --wait \
                --timeout 300s

              echo "Registering OrbitStack staging Argo CD Application..."
              /usr/local/bin/kubectl apply -f https://raw.githubusercontent.com/Rajiv6165/orbitstack/main/k8s/argocd/application-staging.yaml

              echo "k3s cluster with Sealed Secrets and Argo CD is online and ready!"
              EOF

  tags = {
    Name                                   = "orbitstack-k3s-node-${var.environment}"
    "kubernetes.io/cluster/orbitstack-k3s" = "owned"
  }
}
